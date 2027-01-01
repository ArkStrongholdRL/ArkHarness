"""Parse CLI options before importing device, policy or engine settings."""
import argparse
import os
from pathlib import Path


def parse_regulation(value):
    return value if value == "highest" else int(value)


def parse_launch(*, live=False, parser=None):
    if parser is None:
        parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--config", type=Path, metavar="FILE",
                        help="YAML file relative to the working directory (default: ARK_HARNESS_CONFIG or config.yaml)")
    if live:
        modes = parser.add_mutually_exclusive_group()
        modes.add_argument("--new", dest="start", action="store_const", const="new",
                           help="start a new match from the event entrance")
        modes.add_argument("--resume", dest="start", action="store_const", const="resume",
                           help="resume the latest saved match (an empty entrance starts a new match except on macOS)")
        modes.add_argument("--attach", dest="start", action="store_const", const="attach",
                           help="take over the current match from preparation without loading a checkpoint")
        parser.add_argument("--attach-stage", metavar="M02", type=str.lower,
                            help="supply the battlefield ID for --attach when terrain markers are covered")
        modes.add_argument("--observe", dest="start", action="store_const", const="observe",
                           help="watch a person play: read the screen and show guidance, with no device input")
        modes.add_argument("--probe", dest="start", action="store_const", const="probe",
                           help="inspect the current screen and model without device input, then exit")
        modes.add_argument("--entrance-only", dest="start", action="store_const", const="entrance",
                           help="open the selected event tab and exit")
        parser.add_argument("--backend", choices=("local", "mcp", "endpoint"),
                            help="override live.backend for this run")
        parser.add_argument("--commander", metavar="ID_OR_NAME",
                            help="override live.commander: target commander for new matches, e.g. band_bonus or 复奏")
        parser.add_argument("--bond", metavar="ID_OR_NAME",
                            help="override live.bond: keep this bond in the briefing group choice, e.g. ursusShip")
        parser.add_argument("--regulation", type=parse_regulation, choices=("highest", *range(1, 21)), metavar="1-20|highest",
                            help="override live.regulation for a new solo match")
        parser.set_defaults(start="current")
    args = parser.parse_args()
    if live and args.attach_stage and args.start != "attach":
        parser.error("--attach-stage requires --attach")
    if args.config is not None:
        os.environ["ARK_HARNESS_CONFIG"] = str(args.config.expanduser().resolve())
    return args
