"""POST /property-detail-propog: the "View Details" card read from propOG.

Covers how a lead's project name becomes a propOG slug (and when it must
NOT), the card's wording for every field, the order the name is looked
for in, the client's two HTTP reads, and that the endpoint never raises.
Record shapes follow propog-prototypes frontend/packages/core/src/schema.ts
(the `Project` the site's /api/projects returns).
"""
import httpx
import pytest

from integrations.propog_client import PropogClient, parse_project_slugs
from models.property_detail import PropertyDetailRequest
from routes import campaign as campaign_routes
from services import campaign_context, propog_property_service as svc

SLUGS = [
    "godrej-reserve-kandivali-east",
    "chandak-treesourus-borivali-east",
    "mahindra-marina-64-malad-west",
    "lodha-sterling-thane-west",
    "lodha-sterling-kolshet-thane-west",
    "one-vara-goregaon-east",
    "lt-ahana-malad-east-0814",
    "mahindra-marina64-malad-west",
    "kolte-patil-serenova-andheri-west",
    "kolte-patil-vivere-goregaon-east",
    "auris-serenity-tower-4-malad-west",
]

GODREJ = {
    "id": "p1", "slug": "godrej-reserve-kandivali-east", "name": "Godrej Reserve",
    "developer": "Godrej Properties", "locality": "Kandivali East", "city": "Mumbai",
    "possession": {"rera": "2029-06", "developer": "2028-12"},
    "configurations": [
        {"bhk": 3, "carpetAreaSqft": [1100, 1180], "startingPrice": 32500000},
        {"bhk": 2, "carpetAreaSqft": [760, 805], "startingPrice": 21900000},
        {"bhk": 2.5, "carpetAreaSqft": [890, 905]},
    ],
    "media": {"images": [{"src": "/media/godrej/1.jpg", "alt": "Godrej Reserve"}],
              "floorPlans": [{"bhk": 2, "label": "2 BHK", "src": "/media/godrej/fp2.png"}]},
}


class FakePropog:
    base_url = "https://propog.co"

    def __init__(self, records=None, slugs=None, fail_list=False):
        self.records = records or {}
        self.slugs = SLUGS if slugs is None else slugs
        self.fail_list = fail_list
        self.fetched = []

    async def list_project_slugs(self):
        if self.fail_list:
            raise httpx.ConnectError("down")
        return self.slugs

    async def fetch_project(self, slug):
        self.fetched.append(slug)
        return self.records.get(slug)

    def absolute(self, src):
        return PropogClient(base_url=self.base_url).absolute(src)


class FakeIndihomes:
    """Only resolve_raw_project's first tier is needed: fetch_project(code)."""

    def __init__(self, by_id=None):
        self.by_id = by_id or {}

    async def fetch_project(self, project_id):
        return self.by_id.get(project_id)

    async def fetch_project_by_name(self, name):
        return None

    async def fetch_filtered_projects(self, filters):
        return []


# --- name -> slug -------------------------------------------------------

@pytest.mark.parametrize("name, slug", [
    ("Godrej Reserve", "godrej-reserve-kandivali-east"),          # a. slug starts with the name
    ("  godrej   RESERVE ", "godrej-reserve-kandivali-east"),     # case and spacing
    ("Treesourus", "chandak-treesourus-borivali-east"),           # b. name inside the slug
    ("Godrej Reserve Wing 1", "godrej-reserve-kandivali-east"),   # c. slug's head inside the name
    # The rest are real pairs: a lead's project name vs propOG's live slug (Dec 2026).
    ("Runwal Auris Serenity Tower 4 Residential", "auris-serenity-tower-4-malad-west"),
    ("L&T Ahana", "lt-ahana-malad-east-0814"),                    # "L&T" is "lt" on propOG
    ("L And T Ahana Tower A", "lt-ahana-malad-east-0814"),
])
def test_slug_for_name_finds_the_one_project(name, slug):
    assert svc.slug_for_name(name, SLUGS) == slug


@pytest.mark.parametrize("name", [
    "Lodha Sterling",      # two projects start with it: never pick one
    "Narang Vivenda",      # not on propOG
    "Vara",                # too short to stand on its own inside a slug
    "Kolte Patil Verve",   # only the developer's name matches, and in two slugs
    "",
])
def test_slug_for_name_refuses_when_not_exactly_one(name):
    assert svc.slug_for_name(name, SLUGS) is None


def test_number_stuck_to_a_word_is_split():
    """mahindra-marina64 vs "Mahindra Marina 64 Phase 3". Two Marina slugs
    exist in the test list, so the longer head decides: marina-64 is the
    only one inside the name."""
    assert svc.tokens("Marina64") == ["marina", "64"]
    assert svc.slug_for_name("Mahindra Marina 64 Phase 3", SLUGS) is None  # two "mahindra marina 64" slugs here
    only = [s for s in SLUGS if s != "mahindra-marina-64-malad-west"]
    assert svc.slug_for_name("Mahindra Marina 64 Phase 3", only) == "mahindra-marina64-malad-west"


def test_an_area_name_is_stopped_by_the_record_check():
    """An area sits inside a slug the way a project name does, so the slug
    step alone would take "Kandivali East". The record check refuses it."""
    assert svc.slug_for_name("Kandivali East", SLUGS) == "godrej-reserve-kandivali-east"
    assert not svc.record_matches("Kandivali East", GODREJ)


def test_record_must_carry_the_name():
    assert svc.record_matches("Godrej Reserve", GODREJ)
    assert svc.record_matches("Godrej Reserve Phase 2", GODREJ)   # either side may be the longer
    assert not svc.record_matches("Godrej Woods", GODREJ)


# --- the card's wording ---------------------------------------------------

def test_card_fields_from_a_full_record():
    r = svc.to_response(GODREJ, FakePropog().absolute)
    assert r.found == "yes" and r.project_confirmed == "yes"
    assert r.code == "godrej-reserve-kandivali-east"
    assert r.project_name == "Godrej Reserve"
    assert r.location == "Kandivali East"
    assert r.configurations == "2 BHK, 2.5 BHK, 3 BHK"
    assert r.carpet_area == "760 - 1,180 sq ft"
    assert r.price_range == "Starts at ₹2.19 Cr"
    assert r.possession_date == "Dec 2028"                     # the developer's date first
    assert r.image_url == "https://propog.co/media/godrej/1.jpg"
    assert r.floor_plan_url == "https://propog.co/media/godrej/fp2.png"
    assert r.detail.splitlines()[0] == "*Godrej Reserve*"


def test_missing_values_read_not_available_yet_never_blank():
    bare = {"slug": "x", "name": "X", "configurations": [], "possession": {}, "media": {"images": []}}
    r = svc.to_response(bare, FakePropog().absolute)
    for field in (r.location, r.configurations, r.carpet_area, r.possession_date):
        assert field == svc.NOT_YET
    assert r.price_range == "Price on request"
    assert r.image_url == "" and r.floor_plan_url == ""


@pytest.mark.parametrize("record, text", [
    ({"configurations": [], "priceToConfirm": True}, "Price to be confirmed"),
    ({"configurations": [{"bhk": 2, "startingPrice": 9500000}], "priceToConfirm": True},
     "Starts at ₹95 L (to be confirmed)"),
    ({"configurations": [{"bhk": 4, "startingPrice": 120000000}]}, "Starts at ₹12 Cr"),
])
def test_price_text(record, text):
    assert svc.price_text(record) == text


def test_micro_locality_is_named_with_its_area():
    assert svc.location_text({"locality": "Kandivali West", "microLocality": "Charkop"}) == "Charkop, Kandivali West"
    assert svc.location_text({"locality": "Kandivali West", "microLocality": "kandivali west"}) == "Kandivali West"


def test_month_text():
    assert svc.month_text("2028-01") == "Jan 2028"
    assert svc.month_text("Ready") == "Ready"
    assert svc.month_text(None) == svc.NOT_YET


# --- where the name comes from --------------------------------------------

@pytest.mark.asyncio
async def test_remembered_name_finds_the_project():
    campaign_context.remember_names("919867700000", "Godrej Reserve", "Godrej Reserve Kandivali")
    propog = FakePropog({"godrej-reserve-kandivali-east": GODREJ})
    r = await svc.resolve(propog, FakeIndihomes(), "9867700000")
    assert r.found == "yes" and r.project_name == "Godrej Reserve"
    assert propog.fetched == ["godrej-reserve-kandivali-east"]


@pytest.mark.asyncio
async def test_request_name_wins_over_remembered_one():
    campaign_context.remember_names("919867700001", "One Vara")
    propog = FakePropog({"godrej-reserve-kandivali-east": GODREJ})
    r = await svc.resolve(propog, FakeIndihomes(), "919867700001", project_name="Godrej Reserve")
    assert r.found == "yes" and r.code == "godrej-reserve-kandivali-east"


@pytest.mark.asyncio
async def test_unfilled_wati_placeholders_are_ignored():
    campaign_context.remember_names("919867700002", "Godrej Reserve")
    propog = FakePropog({"godrej-reserve-kandivali-east": GODREJ})
    r = await svc.resolve(propog, FakeIndihomes(), "919867700002",
                          project_code="@project_code", project_name="{{project_name}}")
    assert r.found == "yes"


@pytest.mark.asyncio
async def test_lead_from_before_names_were_kept_uses_its_code():
    """Campaigned before this change: only the IndiHomes code is on record."""
    campaign_context.remember("919867700003", "INV_KE_900")
    indihomes = FakeIndihomes({"INV_KE_900": {"projectName": "INV_KE_900", "displayName": "Godrej Reserve "}})
    propog = FakePropog({"godrej-reserve-kandivali-east": GODREJ})
    r = await svc.resolve(propog, indihomes, "919867700003")
    assert r.found == "yes" and r.project_name == "Godrej Reserve"


@pytest.mark.asyncio
async def test_second_name_is_tried_when_the_first_matches_nothing():
    campaign_context.remember_names("919867700004", "Reserve by Godrej (Meta form)", "Godrej Reserve")
    propog = FakePropog({"godrej-reserve-kandivali-east": GODREJ})
    r = await svc.resolve(propog, FakeIndihomes(), "919867700004")
    assert r.found == "yes"


# --- failures end in found=no, never a 500 ----------------------------------

@pytest.mark.asyncio
async def test_no_known_project_is_found_no_with_every_card_field_set():
    r = await svc.resolve(FakePropog(), FakeIndihomes(), "919867700005")
    assert r.found == "no" and r.project_confirmed == "no"
    assert r.location == r.carpet_area == r.price_range == svc.NOT_YET
    # Never blank: WATI drops an empty value and prints "{{project_name}}".
    assert r.project_name == svc.UNKNOWN_PROJECT


@pytest.mark.asyncio
async def test_project_not_on_propog_keeps_the_name_for_the_confirm_question():
    campaign_context.remember_names("919867700006", "Narang Vivenda")
    r = await svc.resolve(FakePropog(), FakeIndihomes(), "919867700006")
    assert r.found == "no" and r.project_name == "Narang Vivenda"


@pytest.mark.asyncio
async def test_site_down_is_found_no():
    campaign_context.remember_names("919867700007", "Godrej Reserve")
    r = await svc.resolve(FakePropog(fail_list=True), FakeIndihomes(), "919867700007")
    assert r.found == "no" and r.project_name == "Godrej Reserve"


@pytest.mark.asyncio
async def test_record_with_another_name_is_refused():
    campaign_context.remember_names("919867700008", "Godrej Reserve")
    wrong = {**GODREJ, "name": "Something Else"}
    r = await svc.resolve(FakePropog({"godrej-reserve-kandivali-east": wrong}), FakeIndihomes(), "919867700008")
    assert r.found == "no"


# --- the route -------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_lead_sees_the_name_from_the_template_not_propogs_wing_name():
    """propOG calls it "Godrej Reserve Wing 1"; the template said "Godrej
    Reserve". The card and {{project_name}} keep the template's name."""
    propog = FakePropog({"godrej-reserve-kandivali-east": {**REAL_GODREJ}})
    r = await svc.resolve(propog, FakeIndihomes(), "919867700012", project_name="  Godrej   Reserve ")
    assert r.found == "yes"
    assert r.project_name == "Godrej Reserve"
    assert r.detail.startswith("*Godrej Reserve*\nby Godrej Properties\n")
    assert "Wing 1" not in r.detail


@pytest.mark.asyncio
async def test_project_name_from_the_wati_contact_works_with_nothing_remembered():
    """The flow sends {{project_name}}, set on the contact when the template
    went out. That alone is enough, even if this server never saw the send."""
    propog = FakePropog({"godrej-reserve-kandivali-east": GODREJ})
    r = await svc.resolve(propog, FakeIndihomes(), "919867700011", project_name="Godrej Reserve")
    assert r.found == "yes" and r.code == "godrej-reserve-kandivali-east"


@pytest.mark.asyncio
async def test_route_reads_projectName_alias(monkeypatch):
    propog = FakePropog({"godrej-reserve-kandivali-east": GODREJ})
    monkeypatch.setattr(campaign_routes, "get_propog_client", lambda: propog)
    monkeypatch.setattr(campaign_routes, "get_indihomes_client", lambda: FakeIndihomes())
    body = PropertyDetailRequest.model_validate({"phone": "919867700009", "projectName": "Godrej Reserve"})
    r = await campaign_routes.property_detail_propog(body)
    assert r.found == "yes" and r.price_range == "Starts at ₹2.19 Cr"


# --- the HTTP client ---------------------------------------------------------

SITEMAP = """<?xml version="1.0"?><urlset>
<url><loc>https://propog.co/project/godrej-reserve-kandivali-east</loc></url>
<url><loc> https://propog.co/project/one-vara-goregaon-east </loc></url>
<url><loc>https://propog.co/project/godrej-reserve-kandivali-east</loc></url>
<url><loc>https://propog.co/kandivali-east</loc></url></urlset>"""


def test_parse_project_slugs_keeps_project_links_once():
    assert parse_project_slugs(SITEMAP) == ["godrej-reserve-kandivali-east", "one-vara-goregaon-east"]


@pytest.mark.asyncio
async def test_client_reads_the_two_public_routes_only():
    seen = []

    def handler(request: httpx.Request):
        seen.append(str(request.url))
        if request.url.path == "/sitemaps/projects.xml":
            return httpx.Response(200, text=SITEMAP)
        if request.url.path == "/api/projects":
            assert request.url.params["slugs"] == "godrej-reserve-kandivali-east"
            return httpx.Response(200, json=[GODREJ])
        return httpx.Response(404)

    client = PropogClient(base_url="https://propog.co/", transport=httpx.MockTransport(handler))
    assert await client.list_project_slugs() == ["godrej-reserve-kandivali-east", "one-vara-goregaon-east"]
    await client.list_project_slugs()  # cached: no second request
    assert (await client.fetch_project("godrej-reserve-kandivali-east"))["name"] == "Godrej Reserve"
    assert seen == ["https://propog.co/sitemaps/projects.xml",
                    "https://propog.co/api/projects?slugs=godrej-reserve-kandivali-east"]
    assert not any("/project/" in url for url in seen)  # never the page buyers open


@pytest.mark.asyncio
async def test_client_returns_none_for_a_slug_the_site_leaves_out():
    client = PropogClient(base_url="https://propog.co",
                          transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[])))
    assert await client.fetch_project("gone-project") is None


def test_absolute_media_urls():
    c = PropogClient(base_url="https://propog.co")
    assert c.absolute("/media/a.jpg") == "https://propog.co/media/a.jpg"
    assert c.absolute("https://cdn.x/a.jpg") == "https://cdn.x/a.jpg"
    assert c.absolute(None) == ""


# --- names are remembered and persisted ------------------------------------

def test_remember_names_drops_blanks_and_repeats_and_survives_a_restart():
    campaign_context.remember_names("919867700010", "Godrej Reserve", "  godrej reserve ", "", None, "GR Kandivali")
    assert campaign_context.get_project_names("919867700010") == ["Godrej Reserve", "GR Kandivali"]
    # A fresh process reads the same file.
    campaign_context._phone_to_project_names.clear()
    campaign_context._loaded_from_disk = False
    assert campaign_context.get_project_names("919867700010") == ["Godrej Reserve", "GR Kandivali"]


# --- the card message (detail), sent whole so WATI can't merge its lines ----

REAL_GODREJ = {  # the live record's shape, 17 Dec 2026
    "slug": "godrej-reserve-kandivali-east", "name": "Godrej Reserve Wing 1", "developer": "Godrej Properties",
    "locality": "Kandivali East", "microLocality": "Akurli", "possession": {"developer": "2030-06"},
    "configurations": [
        {"bhk": 2, "carpetAreaSqft": [766, 822], "startingPrice": 23500000, "priceTypeLabel": "onwards"},
        {"bhk": 3, "startingPrice": 59400000, "priceTypeLabel": "onwards"},
        {"bhk": 4, "startingPrice": 72500000, "priceTypeLabel": "onwards"},
    ],
    "media": {"images": []},
}


def test_card_is_one_message_with_a_line_per_bhk():
    assert svc.card_text(REAL_GODREJ) == (
        "*Godrej Reserve Wing 1*\n"
        "by Godrej Properties\n"
        "\U0001F4CD Akurli, Kandivali East\n"
        "\n"
        "\U0001F3E0 2 BHK \u00b7 766\u2013822 sq ft \u00b7 ₹2.35 Cr onwards\n"
        "\U0001F3E0 3 BHK \u00b7 ₹5.94 Cr onwards\n"
        "\U0001F3E0 4 BHK \u00b7 ₹7.25 Cr onwards\n"
        "\n"
        "\U0001F4C5 Possession: Jun 2030"
    )
    assert svc.to_response(REAL_GODREJ, FakePropog().absolute).detail == svc.card_text(REAL_GODREJ)


def test_bhk_lines_merge_rows_of_one_bhk_and_say_what_is_missing():
    project = {"configurations": [
        {"bhk": 2, "carpetAreaSqft": [700, 720], "startingPrice": 21000000},
        {"bhk": 2, "carpetAreaSqft": [740, 760], "startingPrice": 19500000, "priceTypeLabel": "all inclusive"},
        {"bhk": 3},
    ]}
    assert svc.bhk_lines(project) == [
        "\U0001F3E0 2 BHK \u00b7 700\u2013760 sq ft \u00b7 ₹1.95 Cr all inclusive",
        "\U0001F3E0 3 BHK \u00b7 price on request",
    ]
    assert svc.bhk_lines({**project, "priceToConfirm": True})[1] == "\U0001F3E0 3 BHK \u00b7 price to be confirmed"


def test_developer_already_in_the_name_is_not_repeated():
    card = svc.card_text({**REAL_GODREJ, "name": "Godrej Properties Reserve"})
    assert "by Godrej" not in card


def test_found_no_card_is_honest_and_never_blank():
    assert svc.not_found("Narang Vivenda").detail.startswith("*Narang Vivenda*\n\n")
    assert svc.not_found().detail.startswith("*The project in our message*")
