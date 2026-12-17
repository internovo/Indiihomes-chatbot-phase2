"""POST /property-detail-propog: the "View Details" card, from propOG.

Same job as services/campaign_property_service.py, same response
fields, so the WATI flow only swaps the webhook URL: every response
variable it saves (project_name, location, configurations, carpet_area,
price_range, possession_date, floor_plan_url, image_url, code,
project_confirmed) keeps its name. Only the source changes, from
IndiHomes' catalogue to the project as propOG's website shows it.

Which project. The WATI flow sends the phone (and a projectCode that is
usually blank). propOG has no IndiHomes codes, so the project is found
by NAME, in this order:
  1. projectName on the request, if the flow ever sends one;
  2. the names campaign_service remembered for this phone when the
     template went out (the lead's own project name first);
  3. for a lead campaigned before (2) existed: the remembered IndiHomes
     code, looked up in the catalogue Phase 2 already reads, for its
     display name.

Name -> slug. propOG's slugs are the project name then the area
("godrej-reserve-kandivali-east"), so a name is matched against the
slugs in the projects sitemap, three ways, each accepted only when
exactly one slug answers:
  a. the slug starts with the name ("Godrej Reserve");
  b. the name sits inside the slug ("Treesourus" in
     "chandak-treesourus-..."), 8+ characters;
  c. the slug's leading words sit inside the name ("Mahindra Marina 64
     Phase 3" -> "mahindra-marina-64-..."), 2+ words and 8+ characters.
Two answers means no answer: a wrong project is worse than an advisor
picking it up. The record that comes back must then carry the name
(propOG's name and the lead's contain one another), or it is refused.

Values. Never blank: a missing one reads "Not available yet", the
propOG site's own wording, because the WATI card prints every line.
Nothing is computed beyond formatting what the record holds.
"""
import re
from typing import Any, Optional

from models.property_detail import PropertyDetailResponse
from services import campaign_context, property_service
from utils.helpers import normalize_phone
from utils.logger import get_logger

logger = get_logger("propog_property_service")

NOT_YET = "Not available yet"
_MIN_CHARS = 8
_PLACEHOLDER_RE = re.compile(r"^\s*(?:@[A-Za-z_][A-Za-z0-9_]*|\{\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\})\s*$")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# --- matching -----------------------------------------------------------

def tokens(text: str) -> list[str]:
    """Lower-case words with every mark a break, and two habits of
    propOG's slugs evened out (both seen in the live sitemap, Dec 2026):
      - a number stuck to a word is split off: "marina64" -> marina 64
        ("mahindra-marina64-malad-west" vs a lead's "Mahindra Marina 64");
      - single letters joined by "&"/"and" are one word: "L&T", "L & T",
        "L And T" -> lt ("lt-ahana-malad-east-0814")."""
    text = (text or "").lower().replace("&", " and ")
    text = re.sub(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", " ", text)
    words = [t for t in re.split(r"[^a-z0-9]+", text) if t]
    out: list[str] = []
    i = 0
    while i < len(words):
        if (i + 2 < len(words) and words[i + 1] == "and"
                and len(words[i]) == 1 and len(words[i + 2]) == 1 and words[i].isalpha() and words[i + 2].isalpha()):
            out.append(words[i] + words[i + 2])
            i += 3
        else:
            out.append(words[i])
            i += 1
    return out


def _run_in(short: list[str], long: list[str]) -> bool:
    n = len(short)
    return n > 0 and any(long[i:i + n] == short for i in range(len(long) - n + 1))


def _chars(words: list[str]) -> int:
    return len(" ".join(words))


def _unique(found: list[str]) -> Optional[str]:
    return found[0] if len(found) == 1 else None


def slug_for_name(name: str, slugs: list[str]) -> Optional[str]:
    """The one slug this name points to, or None (no match, or more than one)."""
    want = tokens(name)
    if not want:
        return None
    parts = {s: tokens(s) for s in slugs}

    # a. the slug starts with the whole name
    hit = _unique([s for s, p in parts.items() if p[:len(want)] == want])
    if hit:
        return hit
    if any(p[:len(want)] == want for p in parts.values()):
        return None  # several projects start with this name: don't pick one

    # b. the whole name inside the slug
    if _chars(want) >= _MIN_CHARS:
        inside = [s for s, p in parts.items() if _run_in(want, p)]
        if inside:
            return _unique(inside)

    # c. the slug's leading words inside the name (the longest lead wins per slug)
    lead_matches = []
    for s, p in parts.items():
        for k in range(len(p), 1, -1):
            head = p[:k]
            if _chars(head) >= _MIN_CHARS and _run_in(head, want):
                lead_matches.append(s)
                break
    return _unique(lead_matches)


def record_matches(name: str, record: dict) -> bool:
    """The record found must carry the name: one contains the other."""
    a, b = tokens(name), tokens(record.get("name") or "")
    if not a or not b:
        return False
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    return _run_in(short, long)


# --- formatting ---------------------------------------------------------

def money(inr: float) -> str:
    """₹2.45 Cr / ₹95 L, the way the propOG site writes a price."""
    if inr >= 1e7:
        return f"₹{inr / 1e7:.2f}".rstrip("0").rstrip(".") + " Cr"
    if inr >= 1e5:
        return f"₹{round(inr / 1e5)} L"
    return f"₹{int(inr):,}"


def _bhk(n: Any) -> str:
    return f"{n:g}" if isinstance(n, (int, float)) else str(n)


def configurations_text(configs: list[dict]) -> str:
    bhks = sorted({c.get("bhk") for c in configs if isinstance(c.get("bhk"), (int, float))})
    return ", ".join(f"{_bhk(b)} BHK" for b in bhks) or NOT_YET


def carpet_text(configs: list[dict]) -> str:
    lows, highs = [], []
    for c in configs:
        area = c.get("carpetAreaSqft")
        if isinstance(area, (list, tuple)) and len(area) == 2 and all(isinstance(x, (int, float)) for x in area):
            lows.append(area[0])
            highs.append(area[1])
    if not lows:
        return NOT_YET
    lo, hi = min(lows), max(highs)
    return f"{lo:,.0f} sq ft" if lo == hi else f"{lo:,.0f} - {hi:,.0f} sq ft"


def price_text(project: dict) -> str:
    prices = [c["startingPrice"] for c in project.get("configurations") or []
              if isinstance(c.get("startingPrice"), (int, float)) and c["startingPrice"] > 0]
    if not prices:
        return "Price to be confirmed" if project.get("priceToConfirm") else "Price on request"
    text = f"Starts at {money(min(prices))}"
    return f"{text} (to be confirmed)" if project.get("priceToConfirm") else text


def month_text(value: Optional[str]) -> str:
    """"2028-12" -> "Dec 2028". Anything else is shown as it came."""
    m = re.fullmatch(r"(\d{4})-(\d{2})(?:-\d{2})?", (value or "").strip())
    if m and 1 <= int(m.group(2)) <= 12:
        return f"{_MONTHS[int(m.group(2)) - 1]} {m.group(1)}"
    return (value or "").strip() or NOT_YET


def location_text(project: dict) -> str:
    micro, locality = project.get("microLocality"), project.get("locality")
    if micro and locality and micro.lower() not in locality.lower():
        return f"{micro}, {locality}"
    return locality or micro or NOT_YET


def _area(area) -> Optional[str]:
    if isinstance(area, (list, tuple)) and len(area) == 2 and all(isinstance(x, (int, float)) for x in area):
        lo, hi = area
        return f"{lo:,.0f} sq ft" if lo == hi else f"{lo:,.0f}\u2013{hi:,.0f} sq ft"
    return None


def bhk_lines(project: dict) -> list[str]:
    """One line per BHK, only what propOG holds for that BHK:
    "🏠 2 BHK · 766–822 sq ft · ₹2.35 Cr onwards". A price the site marks
    as not confirmed says so; a BHK with no price says "price on request".
    One line per BHK because a single range across them read wrong: a
    project with 2, 3 and 4 BHK showed only the 2 BHK's carpet area."""
    by_bhk: dict = {}
    for c in project.get("configurations") or []:
        if isinstance(c, dict) and isinstance(c.get("bhk"), (int, float)):
            by_bhk.setdefault(c["bhk"], []).append(c)
    lines = []
    for bhk in sorted(by_bhk):
        rows = by_bhk[bhk]
        areas = [r["carpetAreaSqft"] for r in rows if _area(r.get("carpetAreaSqft"))]
        prices = [r for r in rows if isinstance(r.get("startingPrice"), (int, float)) and r["startingPrice"] > 0]
        parts = [f"{_bhk(bhk)} BHK"]
        if areas:
            parts.append(_area([min(a[0] for a in areas), max(a[1] for a in areas)]))
        if prices:
            cheapest = min(prices, key=lambda r: r["startingPrice"])
            label = (cheapest.get("priceTypeLabel") or "onwards").strip()
            price = f"{money(cheapest['startingPrice'])} {label}"
            parts.append(f"{price} (to be confirmed)" if project.get("priceToConfirm") else price)
        else:
            parts.append("price to be confirmed" if project.get("priceToConfirm") else "price on request")
        lines.append("\U0001F3E0 " + " \u00b7 ".join(parts))
    return lines


def card_text(project: dict, display_name: Optional[str] = None) -> str:
    """The whole "View Details" message, ready to send as it is.

    Built here rather than in the WATI message node because WATI joined
    the node's lines into one (seen live, 17 Dec 2026), and because a
    change of wording is then a deploy, not a flow edit. WhatsApp shows
    *text* as bold. Blank lines group the name, the homes and the date."""
    name = display_name or project.get("name") or ""
    developer = (project.get("developer") or "").strip()
    head = [f"*{name}*"]
    if developer and developer.lower() not in name.lower():
        head.append(f"by {developer}")
    head.append(f"\U0001F4CD {location_text(project)}")
    homes = bhk_lines(project) or [f"\U0001F3E0 {NOT_YET}"]
    possession = project.get("possession") or {}
    when = month_text(possession.get("developer") or possession.get("rera"))
    return "\n".join(head) + "\n\n" + "\n".join(homes) + f"\n\n\U0001F4C5 Possession: {when}"


def to_response(project: dict, absolute, display_name: Optional[str] = None) -> PropertyDetailResponse:
    """display_name: the name the lead already saw in the template ("Godrej
    Reserve"), shown in place of propOG's record name ("Godrej Reserve
    Wing 1"), which names a wing or phase the lead never asked about.
    Asked for on 17 Dec 2026 after the first live test."""
    configs = [c for c in project.get("configurations") or [] if isinstance(c, dict)]
    possession = project.get("possession") or {}
    media = project.get("media") or {}
    images = [i.get("src") for i in media.get("images") or [] if isinstance(i, dict) and i.get("src")]
    plans = [f.get("src") for f in media.get("floorPlans") or [] if isinstance(f, dict) and f.get("src")]

    name = display_name or project.get("name") or ""
    location = location_text(project)
    configurations = configurations_text(configs)
    carpet = carpet_text(configs)
    price = price_text(project)
    when = month_text(possession.get("developer") or possession.get("rera"))
    detail = card_text(project, display_name)
    return PropertyDetailResponse(
        found="yes", project_confirmed="yes", code=project.get("slug") or "", project_name=name,
        detail=detail, location=location, price_range=price, configurations=configurations,
        carpet_area=carpet, possession_date=when,
        floor_plan_url=absolute(plans[0]) if plans else "", image_url=absolute(images[0]) if images else "",
    )


# --- the endpoint's work ------------------------------------------------

# Shown as {{project_name}} when no project name is known at all. Never
# blank: WATI does not store an empty value, so a blank here leaves the
# contact without the attribute and the message prints "{{project_name}}".
UNKNOWN_PROJECT = "the project in our message"


def not_found(name: str = "") -> PropertyDetailResponse:
    """found=no sends the flow to "Just to confirm - are you interested in
    {{project_name}}?", and "Yes" then prints the card. Every card field is
    set, to "Not available yet", so that card never shows another
    project's values left on the contact from an earlier tap."""
    shown = name or UNKNOWN_PROJECT
    return PropertyDetailResponse(
        found="no", project_confirmed="no", project_name=shown, location=NOT_YET,
        configurations=NOT_YET, carpet_area=NOT_YET, price_range=NOT_YET, possession_date=NOT_YET,
        # The card "Yes, that's right" then prints: honest, and never another
        # project's card left on the contact from an earlier tap.
        detail=f"*{shown[:1].upper() + shown[1:]}*\n\nThe latest details for this project aren't on propOG yet. "
               "An advisor will share them with you shortly.",
    )


def _usable(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return None if not value or _PLACEHOLDER_RE.match(value) else value


async def _names_for(phone: str, request_name: Optional[str], request_code: Optional[str],
                     indihomes_client) -> list[str]:
    names = [n for n in [_usable(request_name), *campaign_context.get_project_names(phone)] if n]
    if names:
        return names
    code = _usable(request_code) or campaign_context.get_project_code(phone)
    if not code or indihomes_client is None:
        return []
    try:
        raw = await property_service.resolve_raw_project(indihomes_client, code, code)
    except Exception as exc:  # noqa: BLE001 - a catalogue outage must end in found=no, not a 500 to WATI
        logger.warning("propog detail: catalogue lookup for code %s failed: %s", code, exc)
        return []
    if not raw:
        return []
    return [n for n in [raw.get("displayName"), raw.get("projectName")] if n]


async def resolve(propog_client, indihomes_client, phone: str, project_code: Optional[str] = None,
                  project_name: Optional[str] = None) -> PropertyDetailResponse:
    """Never raises: every failure is found=no, which the flow already
    routes to "Just to confirm - are you interested in ...?"."""
    phone = normalize_phone(phone)
    names = await _names_for(phone, project_name, project_code, indihomes_client)
    if not names:
        logger.warning("propog detail: no project name known for %s", phone)
        return not_found()
    try:
        slugs = await propog_client.list_project_slugs()
    except Exception as exc:  # noqa: BLE001
        logger.error("propog detail: could not read propOG's project list: %s", exc)
        return not_found(names[0])

    for name in names:
        slug = slug_for_name(name, slugs)
        if not slug:
            continue
        try:
            record = await propog_client.fetch_project(slug)
        except Exception as exc:  # noqa: BLE001
            logger.error("propog detail: could not read %s: %s", slug, exc)
            continue
        if record and record_matches(name, record):
            logger.info("propog detail: %s -> %s (from name %r)", phone, slug, name)
            # The lead's own name for it, as the template showed it.
            return to_response(record, propog_client.absolute, display_name=" ".join(name.split()))
        logger.warning("propog detail: %s does not carry the name %r; not used", slug, name)

    logger.warning("propog detail: no propOG project for %s (names %r)", phone, names)
    # The name is still returned, so "are you interested in X?" reads right.
    return not_found(names[0])
