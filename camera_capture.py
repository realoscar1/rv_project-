"""Capture one Raspberry Pi camera still; optional explicit arrival-cell crop."""
import argparse
from pathlib import Path
import shutil
import subprocess


def capture(output, camera=None, crop=None):
    program = camera or shutil.which('rpicam-still') or shutil.which('libcamera-still')
    if not program:
        raise RuntimeError('Install or configure rpicam-still / libcamera-still on the camera Raspberry Pi')
    output = Path(output)
    if output.suffix.lower() not in ('.jpg', '.jpeg', '.png'):
        raise ValueError('Use a JPG or PNG output file')
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([program, '--nopreview', '--timeout', '1000', '-o', str(output)],
                   check=True, timeout=30)
    if crop is not None:
        from PIL import Image, ImageOps
        with Image.open(output) as source:
            image = ImageOps.exif_transpose(source)
            left, top, right, bottom = crop
            if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
                raise ValueError('Crop must be inside the captured image')
            dest = output.with_name(output.stem + '_arrival' + output.suffix)
            image.crop(tuple(crop)).save(dest)
            return dest
    return output


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--crop', nargs=4, type=int, metavar=('LEFT', 'TOP', 'RIGHT', 'BOTTOM'))
    args = p.parse_args()
    try:
        print(capture(args.output, crop=args.crop))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        p.exit(1, f'Camera capture: {exc}\n')


if __name__ == '__main__':
    main()
