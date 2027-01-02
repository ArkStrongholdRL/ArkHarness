"""Build a local name-verification index from foot-aligned transparent operator renders."""

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from harness.paths import ROOT
from harness.screen.recognition.pose_templates import HEIGHT, INDEX, LOWER, MIN_AREA, WIDTH, visible_mask

OUTPUT = ROOT / ".local" / INDEX.name


def renders(source):
    if source.is_dir():
        for path in sorted(source.glob("*/*.png")):
            with Image.open(path) as image:
                yield path.parent.name, image.convert("RGBA")
        return
    # VOD render packs store [name, outfit, view] and BGRA pixels.
    with np.load(source, allow_pickle=False) as pack:
        names, pixels = pack["names"], pack["bgra"]
        if (names.ndim != 2 or names.shape[1] < 1 or names.dtype.kind != "U" or pixels.dtype != np.uint8
                or pixels.shape != (len(names), 140, 160, 4)):
            raise ValueError(f"Invalid render pack: {source}")
        for name, bgra in zip(names[:, 0], pixels):
            yield str(name), Image.fromarray(bgra[:, :, [2, 1, 0, 3]])


def sample(image, offset=0):
    if image.size != (160, 140):
        raise ValueError("Expected 160 x 140 RGBA with the foot at (80, 119)")
    alpha = image.getchannel("A")
    color = Image.new("RGB", image.size, (125, 125, 125))
    color.paste(image, mask=alpha)
    rgb = np.asarray(color, np.float32) - .8 * np.asarray(color.filter(ImageFilter.GaussianBlur(4)), np.float32)
    mask = np.asarray(alpha.filter(ImageFilter.GaussianBlur(.7)), np.float32)

    def pool(array):
        return array[38 + offset:83 + offset, 53:107].reshape(HEIGHT, 3, WIDTH, 3, -1).mean((1, 3))

    weights = pool(mask)
    pixels = pool(rgb * mask[:, :, None]) / np.maximum(1, weights)
    return np.rint(pixels).astype(np.int16), np.rint(weights[:, :, 0]).astype(np.uint8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path, help="directory with <operator>/*.png or a VOD pose pack")
    args = parser.parse_args()
    names, images, masks, offsets = [], [], [], []
    for source in args.sources:
        for name, rgba in renders(source):
            for offset in (0, LOWER):
                image, mask = sample(rgba, offset)
                if not name or visible_mask(mask).sum() < MIN_AREA:
                    continue
                names.append(name)
                images.append(image)
                masks.append(mask)
                offsets.append(offset)
                break
    if len(set(names)) < 2:
        parser.error("Need visible poses for at least two different operators")
    OUTPUT.parent.mkdir(exist_ok=True)
    temp = OUTPUT.with_suffix(".tmp")
    with temp.open("wb") as stream:
        np.savez_compressed(stream, version=2, labels=names, images=images, masks=masks,
                            offsets=np.array(offsets, np.uint8))
    temp.replace(OUTPUT)
    print(OUTPUT, len(set(names)), "names,", len(names), "poses")


if __name__ == "__main__":
    main()
