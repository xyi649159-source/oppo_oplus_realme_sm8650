"""Collect stock kernel references locally and compare module CRCs in CI."""

import argparse
import gzip
import hashlib
import json
import pathlib
import struct
import subprocess
import tarfile


def sections(data):
    if data[:6] != b"\x7fELF\x02\x01":
        raise ValueError("Expected little-endian ELF64 kernel module")
    offset = struct.unpack_from("<Q", data, 40)[0]
    size, count, strings_index = struct.unpack_from("<HHH", data, 58)
    headers = [struct.unpack_from("<IIQQQQIIQQ", data, offset + i * size)
               for i in range(count)]
    names_header = headers[strings_index]
    names = data[names_header[4]:names_header[4] + names_header[5]]
    result = {}
    for header in headers:
        end = names.find(b"\0", header[0])
        name = names[header[0]:end].decode("ascii")
        result[name] = data[header[4]:header[4] + header[5]]
    return result


def module_info(data):
    parts = sections(data)
    versions = parts.get("__versions", b"")
    if len(versions) % 64:
        raise ValueError("Unexpected __versions entry size")
    imports = {}
    for position in range(0, len(versions), 64):
        crc = struct.unpack_from("<Q", versions, position)[0] & 0xffffffff
        name = versions[position + 8:position + 64].split(b"\0", 1)[0].decode("ascii")
        imports[name] = f"0x{crc:08x}"
    info = {}
    for item in parts.get(".modinfo", b"").split(b"\0"):
        if b"=" in item:
            key, value = item.decode("utf-8").split("=", 1)
            info[key] = value
    exports = [name.decode("ascii") for name in
               parts.get("__ksymtab_strings", b"").split(b"\0") if name]
    return imports, info, exports


def collect(project, serial):
    references = project / "build" / "reference"
    references.mkdir(parents=True, exist_ok=True)
    private = project / "backups"
    private.mkdir(exist_ok=True)
    archive = private / "nova-ak3-stock-modules.tar.gz"

    def adb_bytes(command):
        return subprocess.run(["adb", "-s", serial, "exec-out", f"su -c '{command}'"],
                              check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE).stdout

    config_gz = adb_bytes("cat /proc/config.gz")
    config = gzip.decompress(config_gz)
    (references / "stock.config").write_bytes(config)
    with archive.open("wb") as stream:
        completed = subprocess.run(
            ["adb", "-s", serial, "exec-out", "su -c 'tar -C / -czf - system_dlkm/lib/modules vendor_dlkm/lib/modules'"],
            stdout=stream, stderr=subprocess.PIPE, check=True)
    if completed.stderr:
        print(completed.stderr.decode("utf-8", errors="replace").strip())

    required, providers, modules, conflicts = {}, set(), [], []
    with tarfile.open(archive, "r:gz") as bundle:
        for member in bundle:
            if not member.isfile() or not member.name.endswith(".ko"):
                continue
            data = bundle.extractfile(member).read()
            imports, info, exports = module_info(data)
            if not imports:
                raise ValueError(f"No module CRCs: {member.name}")
            providers.update(exports)
            for name, crc in imports.items():
                previous = required.setdefault(name, crc)
                if previous != crc:
                    conflicts.append({"symbol": name, "first": previous, "other": crc})
            modules.append({"name": member.name, "vermagic": info.get("vermagic"),
                            "sha256": hashlib.sha256(data).hexdigest(),
                            "import_count": len(imports), "export_count": len(exports)})
    if conflicts:
        raise ValueError(f"Stock module CRC conflicts: {conflicts[:8]}")
    result = {"kernel_release": adb_bytes("uname -r").decode().strip(),
              "config_sha256": hashlib.sha256(config).hexdigest(),
              "modules": modules, "required_crcs": dict(sorted(required.items())),
              "stock_module_exports": sorted(providers)}
    (references / "stock-abi.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"modules": len(modules), "required_symbols": len(required),
                      "module_exports": len(providers), "kernel_release": result["kernel_release"],
                      "config_sha256": result["config_sha256"],
                      "archive_bytes": archive.stat().st_size}, indent=2))


def verify(reference_path, symvers, output):
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    actual = {}
    for line in symvers.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 3:
            actual[fields[1]] = fields[0].lower()
    providers = set(reference["stock_module_exports"])
    mismatches, missing, compared = [], [], 0
    for name, expected in reference["required_crcs"].items():
        if name in actual:
            compared += 1
            if actual[name] != expected:
                mismatches.append({"symbol": name, "stock": expected, "built": actual[name]})
        elif name not in providers:
            missing.append(name)
    result = {"status": "passed" if not mismatches and not missing else "failed",
              "compared": compared, "crc_mismatches": mismatches,
              "missing_kernel_exports": missing,
              "scope": "Static module symbol and CRC check; not a boot or hardware test"}
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"status": result["status"], "compared": compared,
                      "crc_mismatches": len(mismatches), "missing_kernel_exports": len(missing)}))
    if result["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collector = commands.add_parser("collect")
    collector.add_argument("--project", type=pathlib.Path, required=True)
    collector.add_argument("--serial", required=True)
    verifier = commands.add_parser("verify")
    verifier.add_argument("--reference", type=pathlib.Path, required=True)
    verifier.add_argument("--symvers", type=pathlib.Path, required=True)
    verifier.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    if args.command == "collect":
        collect(args.project, args.serial)
    else:
        verify(args.reference, args.symvers, args.output)
