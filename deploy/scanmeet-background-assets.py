"""Copy/check pinned browser background assets, without downloading at runtime."""
import argparse
from hashlib import sha256
from pathlib import Path
from shutil import copyfile

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "app/static/vendor/scanmeet-segmenter/0.10.21"
EXPECTED = {
    "vision_bundle.mjs": "40f4123dfcd75cfa58add046919cc6f52fde66f009ff582997c09ba54c6ba27c",
    "wasm/vision_wasm_internal.js": "4a97e2520ba506c680ecd6ba6acfb146888afa0e2746d57f205352bc6ebb82eb",
    "wasm/vision_wasm_internal.wasm": "f00ec4731faa23b3e714d00e88d4d10e2df5c0a427d3a2b4ae6e3526fdd14ef7",
    "wasm/vision_wasm_nosimd_internal.js": "927def7b465c51b86e4b3060f93646aca4e27121f4b8fc0483786e407ea9cf1f",
    "wasm/vision_wasm_nosimd_internal.wasm": "3821ea9b1f7fb8c549ef2a064ef5c85750bf375c545a49fd6eea0df44a95f1f4",
    "selfie_segmenter_landscape.tflite": "490e9ea734313e0de10fa0cd9e3c6133e36ea4db2b7a49bde9ef019f72796b8e",
}


def verify(sources):
    for name, digest in EXPECTED.items():
        try:
            actual = sha256(sources[name].read_bytes()).hexdigest()
        except OSError as exc:
            raise SystemExit(f"Missing background asset: {name}") from exc
        if actual != digest:
            raise SystemExit(f"Hash mismatch for background asset: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--npm-package", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    if not options.check:
        if not options.npm_package or not options.model:
            parser.error("Supply pinned npm package and model, or use --check.")
        sources = {name: options.npm_package / name for name in EXPECTED}
        sources["selfie_segmenter_landscape.tflite"] = options.model
        verify(sources)
        for name, path in sources.items():
            destination = DEST / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            copyfile(path, destination)
    verify({name: DEST / name for name in EXPECTED})
    print(f"Checked {len(EXPECTED)} pinned ScanMeet background assets.")


if __name__ == "__main__":
    main()
