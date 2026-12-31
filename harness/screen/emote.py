"""Send one emote on explicit request."""

import argparse

from ..launch import parse_launch


def send_emote(tasker, slot: int, *, page: int | None = None) -> dict:
    """Select a zero-based slot in row-major order. Never retry a submission."""
    if type(slot) is not int or not 0 <= slot < 6:
        raise ValueError("Emote slot must be an integer in 0..5")
    if page is not None and (type(page) is not int or not 0 <= page < 4):
        raise ValueError("Emote page must be an integer in 0..3")
    from .session import run

    pick = f"Emote.Pick{slot}"
    submit = pick if page is None else f"Scene.EmotePage{page}"
    result = run(tasker, "Emote.Send", {"Emote.Send": {"anchor": {"Emote.Submit": submit, "Emote.PickSlot": pick}}})
    if not result.finished(pick):
        raise RuntimeError(f"表情操作未完成，请检查交流入口、表情面板和页码（{result.last or 'Emote.Send'}）")
    return {"slot": slot, "submitted": True, **({"page": page} if page is not None else {})}


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False, description="手动发送一次表情")
    parser.add_argument("--page", type=int, choices=range(4), help="从左到右 0–3，省略时使用当前页")
    parser.add_argument("--slot", type=int, required=True, choices=range(6), help="从左到右，上排 0–2，下排 3–5")
    args = parse_launch(parser=parser)

    from .capture import session

    device = session(read_only=False)
    try:
        send_emote(device.tasker, args.slot, page=args.page)
    except RuntimeError as error:
        parser.exit(1, f"{error}\n")
    print(f"已提交表情点击（页码 {args.page if args.page is not None else '当前页'}，槽位 {args.slot}）")


if __name__ == "__main__":
    main()
