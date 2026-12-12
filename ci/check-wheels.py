from email.parser import BytesParser
from pathlib import Path
import sys
import tarfile
import tomllib
from zipfile import ZipFile


directory = Path(sys.argv[1])
release = len(sys.argv) > 2
manifest = Path(__file__).resolve().parents[1] / "ext_rust" / "Cargo.toml"
with manifest.open("rb") as package_reader:
    version = tomllib.load(package_reader)["package"]["version"]
if release and sys.argv[2] not in (f"v{version}", "main"):
    raise SystemExit(f"{sys.argv[2]} does not match the package version {version}")
wheels = sorted(directory.glob("*.whl"))
if not wheels:
    raise SystemExit(f"No wheels found in {directory}")
for path in wheels:
    with ZipFile(path) as wheel:
        metadata_name, = (name for name in wheel.namelist() if name.endswith(".dist-info/METADATA"))
        wheel_name, = (name for name in wheel.namelist() if name.endswith(".dist-info/WHEEL"))
        metadata = BytesParser().parsebytes(wheel.read(metadata_name))
        tags = BytesParser().parsebytes(wheel.read(wheel_name)).get_all("Tag", [])
        if metadata.get("Version") != version or not path.name.startswith(f"goygram-{version}-"):
            raise SystemExit(f"{path.name}: does not match GoyGram {version}")
        if metadata.get("Requires-Python") != ">=3.13":
            raise SystemExit(f"{path.name}: Requires-Python does not match the 3.13 ABI floor")
        if not tags or any(not tag.startswith("cp313-abi3-") for tag in tags):
            raise SystemExit(f"{path.name}: expected cp313-abi3 tags, found {tags}")
        if path.name.removesuffix(".whl").rsplit("-", 3)[-3:-1] != ["cp313", "abi3"]:
            raise SystemExit(f"{path.name}: filename does not advertise the cp313-abi3 tags")
        print(path.name)

if release:
    sources = sorted(directory.glob("*.tar.gz"))
    if len(sources) != 1 or sources[0].name != f"goygram-{version}.tar.gz":
        raise SystemExit(f"Expected one GoyGram {version} source distribution, found {sources}")
    with tarfile.open(sources[0], "r:gz") as archive:
        package_info = archive.extractfile(f"goygram-{version}/PKG-INFO")
        if package_info is None:
            raise SystemExit("Source distribution does not include package metadata")
        meta = BytesParser().parsebytes(package_info.read())
        if meta.get("Version") != version or meta.get("Requires-Python") != ">=3.13":
            raise SystemExit("Source distribution version or Python requirement disagrees with the wheels")
