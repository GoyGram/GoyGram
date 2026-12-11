from email.parser import BytesParser
from pathlib import Path
import sys
from zipfile import ZipFile


directory = Path(sys.argv[1])
wheels = sorted(directory.glob("*.whl"))
if not wheels:
    raise SystemExit(f"No wheels found in {directory}")
for path in wheels:
    with ZipFile(path) as wheel:
        metadata_name, = (name for name in wheel.namelist() if name.endswith(".dist-info/METADATA"))
        wheel_name, = (name for name in wheel.namelist() if name.endswith(".dist-info/WHEEL"))
        metadata = BytesParser().parsebytes(wheel.read(metadata_name))
        tags = BytesParser().parsebytes(wheel.read(wheel_name)).get_all("Tag", [])
        if metadata.get("Requires-Python") != ">=3.13":
            raise SystemExit(f"{path.name}: Requires-Python does not match the 3.13 ABI floor")
        if not tags or any(not tag.startswith("cp313-abi3-") for tag in tags):
            raise SystemExit(f"{path.name}: expected cp313-abi3 tags, found {tags}")
        if path.name.removesuffix(".whl").rsplit("-", 3)[-3:-1] != ["cp313", "abi3"]:
            raise SystemExit(f"{path.name}: filename does not advertise the cp313-abi3 tags")
        print(path.name)
