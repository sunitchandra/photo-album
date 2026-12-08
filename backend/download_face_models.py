"""Download verified OpenCV Zoo model weights, without uploading any photos."""

import hashlib
import os
from pathlib import Path
from urllib.request import urlopen

BASE = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("PHOTO_ALBUM_DATA", BASE / "data")).resolve()
MODELS = {
    "face_detection_yunet_2023mar.onnx": (
        "face_detection_yunet",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "face_recognition_sface_2021dec.onnx": (
        "face_recognition_sface",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
}


def main():
    folder = DATA / "models"
    folder.mkdir(parents=True, exist_ok=True)
    for name, (directory, expected) in MODELS.items():
        target = folder / name
        if (
            target.exists()
            and hashlib.sha256(target.read_bytes()).hexdigest() == expected
        ):
            print(f"{name}: already installed")
            continue
        temporary = folder / (name + ".download")
        url = f"https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/{directory}/{name}"
        print(f"Downloading {name}...", flush=True)
        digest = hashlib.sha256()
        try:
            with urlopen(url, timeout=90) as response, temporary.open("wb") as out:
                while chunk := response.read(1024 * 1024):
                    digest.update(chunk)
                    out.write(chunk)
            if digest.hexdigest() != expected:
                raise ValueError(f"Checksum failed for {name}")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        print(f"{name}: verified")


if __name__ == "__main__":
    main()
