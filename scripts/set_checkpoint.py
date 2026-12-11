"""Set the get-new-leads checkpoint to an exact instant, for the move from
IndiHomes to propOG.

    python scripts/set_checkpoint.py --at 2026-12-15T10:30:00+05:30
    python scripts/set_checkpoint.py --at now

Why at cutover: propOG's get-new-leads also returns leads propOG captured
itself (its own Meta/Housing pulls, website, referrals) that IndiHomes
never had. With the old checkpoint, the first poll against propOG would
send a template to every one of those created since then. Setting it to
the switch time means only leads that arrive after the switch are
campaigned.

- Validates the time and stores it the way the worker does
  (UTC, "YYYY-MM-DDTHH:MM:SS.000Z").
- Writes through utils/checkpoint.save_checkpoint: the same file and the
  same atomic tmp + os.replace.
- Prints the old and new value.
- STOP the service first (systemctl stop indihomes-phase2). A running
  worker saves its own checkpoint after each cycle and would overwrite
  this one.
"""
import argparse
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import checkpoint  # noqa: E402


def to_checkpoint(value: str) -> str:
    """'now' or an ISO-8601 time WITH an offset -> the worker's UTC format.
    A time without a zone is refused: it is ambiguous between IST and UTC."""
    if value.strip().lower() == "now":
        when = datetime.now(timezone.utc)
    else:
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if when.tzinfo is None:
            raise ValueError("give a time zone, e.g. 2026-12-15T10:30:00+05:30 or ...Z")
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--at", required=True, help="ISO-8601 time with a zone, or 'now'")
    args = ap.parse_args(argv)
    try:
        value = to_checkpoint(args.at)
    except ValueError as exc:
        print(f"Not a usable time: {exc}", file=sys.stderr)
        return 2
    previous = checkpoint.peek()
    checkpoint.save_checkpoint(value)
    print(f"Checkpoint: {previous} -> {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
