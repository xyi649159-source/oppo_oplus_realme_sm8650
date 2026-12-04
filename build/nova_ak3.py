"""Pinned Nova AK3 build for the captured Ace 3 Pro stock interface."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
WORK = PROJECT / "work"
COMMON = WORK / "kernel_platform/common"
DIST = PROJECT / "dist"
RELEASE = "6.1.157-android14-11-o-g00d81d97d759"
PINS = json.loads((ROOT / "sources.json").read_text())
DOWNLOADS = WORK / "downloads"


def run(*args, cwd=None, **kwargs):
    print("+", " ".join(str(a) for a in args), flush=True)
    return subprocess.run([str(a) for a in args], cwd=cwd, check=True, **kwargs)


def fetch(url, target, expected=None):
    target.parent.mkdir(parents=True, exist_ok=True)
    print("Download:", url, flush=True)
    with urllib.request.urlopen(url, timeout=90) as response, target.open("wb") as stream:
        shutil.copyfileobj(response, stream)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    if expected and digest != expected:
        raise RuntimeError(f"SHA-256 mismatch for {target.name}: {digest}")
    return digest


def archive(repo, sha, destination):
    package = DOWNLOADS / (repo.replace("/", "_") + "-" + sha[:12] + ".tar.gz")
    digest = fetch(f"https://codeload.github.com/{repo}/tar.gz/{sha}", package)
    with tarfile.open(package, "r:gz") as bundle:
        for member in bundle:
            path = member.name.split("/", 1)
            if len(path) == 1 or not path[1]:
                continue
            member.name = (destination / path[1]).relative_to(WORK).as_posix()
            bundle.extract(member, WORK, filter="data")
    return digest


def apply_patch(url, filename, *, exclude=(), git_patch=False):
    target = DOWNLOADS / filename
    fetch(url, target)
    text = target.read_text()
    if exclude:
        pieces = re.split(r"(?=^diff --git )", text, flags=re.M)
        text = "".join(part for part in pieces if not any(
            part.startswith(f"diff --git a/{path} b/{path}") for path in exclude))
        target.write_text(text)
    if git_patch:
        # LZ4 contains renames and a Git binary patch; GNU patch loses those.
        prefix = "--directory=" + COMMON.relative_to(PROJECT).as_posix()
        run("git", "apply", "--check", prefix, target, cwd=PROJECT)
        run("git", "apply", prefix, target, cwd=PROJECT)
    else:
        run("patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", target, cwd=COMMON)


def replace_required(path, before, after, count=1):
    text = path.read_text()
    found = text.count(before)
    if found != count:
        raise RuntimeError(f"{path}: expected {count} matches for {before!r}, found {found}")
    path.write_text(text.replace(before, after))


def parse_config(path):
    result = {}
    for line in path.read_text().splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
            result[key] = value
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            result[line[2:-11]] = "n"
    return result


def adapt_susfs_for_nova(patch):
    # Match Nova's real hook declarations rather than the BakaSU donor.
    patch = patch.replace("extern struct static_key_true ksu_su_compat_enabled;",
                          "extern bool ksu_su_compat_enabled;")
    patch = patch.replace("static_branch_likely(&ksu_su_compat_enabled)",
                          "likely(READ_ONCE(ksu_su_compat_enabled))")
    patch = patch.replace("extern __attribute__((cold)) void ksu_handle_sys_read(unsigned int fd);",
                          "extern int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr);")
    patch = patch.replace("ksu_handle_sys_read(fd);", "ksu_handle_sys_read(fd, &buf, &count);")
    # 6.1.157 keeps the Oplus PGO entry here; register susfs.o separately.
    patch = "".join(part for part in re.split(r"(?=^diff --git )", patch, flags=re.M)
                    if not part.startswith("diff --git a/fs/Makefile b/fs/Makefile"))
    old_include = ("@@ -97,6 +97,10 @@\n #include <linux/resctrl.h>\n"
                   " #include <linux/cn_proc.h>\n #include <linux/cpufreq_times.h>\n")
    new_include = old_include.replace("-97,6 +97,10", "-97,7 +97,11")
    new_include += " #include <linux/dma-buf.h>\n"
    old_smap = ("@@ -884,6 +922,13 @@ static int show_smap(struct seq_file *m, void *v)\n"
                " \tstruct vm_area_struct *vma = v;\n \tstruct mem_size_stats mss;\n")
    new_smap = old_smap.replace("-884,6 +922,13", "-884,10 +922,17")
    new_smap += (" #if defined(CONFIG_CONT_PTE_HUGEPAGE) && defined(CONFIG_CONT_PTE_HUGEPAGE_DEBUG)\n"
                 " \tchar buf[256];\n \tchar *p;\n #endif\n")
    for before, after in ((old_include, new_include), (old_smap, new_smap)):
        if patch.count(before) != 1:
            raise RuntimeError("Unexpected pinned SUSFS context: " + before.splitlines()[0])
        patch = patch.replace(before, after)
    return patch


def configure():
    seed = ROOT / "reference/stock.config"
    options = parse_config(seed)
    # The captured config points to an OEM-private Bazel output. Recreate the
    # export keep-list from observed module imports and the public GKI lists.
    reference = json.loads((ROOT / "reference/stock-abi.json").read_text())
    symbols = set(reference["required_crcs"]) | set(reference["stock_module_exports"])
    for source in (COMMON / "android").glob("abi_gki_aarch64*"):
        if source.is_file():
            symbols.update(line.strip() for line in source.read_text().splitlines()
                           if re.fullmatch(r"[A-Za-z_]\w*", line.strip()))
    whitelist = COMMON / "stock-required-symbols.list"
    whitelist.write_text("\n".join(sorted(symbols)) + "\n")
    shutil.copy2(whitelist, DIST / whitelist.name)
    values = {
        "CONFIG_KSU": "y", "CONFIG_KSU_SUSFS": "y", "CONFIG_KPM": "y",
        "CONFIG_KALLSYMS": "y", "CONFIG_KALLSYMS_ALL": "y",
        "CONFIG_KSU_FEATURE_ADBROOT": "n", "CONFIG_KSU_DEBUG": "n",
        "CONFIG_MQ_IOSCHED_SSG": "y", "CONFIG_MQ_IOSCHED_SSG_CGROUP": "y",
        "CONFIG_REKERNEL": "y", "CONFIG_BBG": "y", "CONFIG_BBG_BLOCK_BOOT": "n",
        "CONFIG_BPF_STREAM_PARSER": "y", "CONFIG_NETFILTER_XT_MATCH_ADDRTYPE": "y",
        "CONFIG_NETFILTER_XT_SET": "y", "CONFIG_IP_SET": "y", "CONFIG_IP_SET_MAX": "65534",
        "CONFIG_IP6_NF_NAT": "y", "CONFIG_IP6_NF_TARGET_MASQUERADE": "y",
        "CONFIG_LOCALVERSION": '""', "CONFIG_LOCALVERSION_AUTO": "n",
        "CONFIG_TCP_CONG_BBR": "n", "CONFIG_CRYPTO_LZ4KD": "n",
        "CONFIG_MODULE_FORCE_LOAD": "n", "CONFIG_SECURITY_SELINUX": "y",
        "CONFIG_MODVERSIONS": "y", "CONFIG_HEADERS_INSTALL": "y",
        "CONFIG_UNUSED_KSYMS_WHITELIST": '"stock-required-symbols.list"',
    }
    for name in ("BITMAP_IP BITMAP_IPMAC BITMAP_PORT HASH_IP HASH_IPMARK HASH_IPPORT "
                 "HASH_IPPORTIP HASH_IPPORTNET HASH_IPMAC HASH_MAC HASH_NETPORTNET "
                 "HASH_NET HASH_NETNET HASH_NETPORT HASH_NETIFACE LIST_SET").split():
        values["CONFIG_IP_SET_" + name] = "y"
    for match in re.finditer(r"^config (KSU_SUSFS\w*)$", (COMMON / "drivers/kernelsu/Kconfig").read_text(), re.M):
        values["CONFIG_" + match[1]] = "y"
    values["CONFIG_LSM"] = options["CONFIG_LSM"][:-1] + ',baseband_guard"'
    output = COMMON / "out"
    output.mkdir(exist_ok=True)
    (output / ".config").write_text(seed.read_text() + "\n" + "\n".join(
        f"# {key} is not set" if value == "n" else f"{key}={value}"
        for key, value in values.items()) + "\n")
    (DIST / "requested-config.json").write_text(json.dumps(values, indent=2) + "\n")


def prepare():
    WORK.mkdir(exist_ok=True)
    DIST.mkdir(exist_ok=True)
    receipt = {"kernel_release_requested": RELEASE, "source_pins": PINS,
               "status": "preparing", "boot_tested": False}
    (DIST / "build-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    # Populate Oplus link targets from the same public source release.
    archive(PINS["vendor"]["repo"], PINS["vendor"]["sha"], WORK)
    archive(PINS["common"]["repo"], PINS["common"]["sha"], COMMON)
    original_version = ".".join(re.search(
        rf"^{name}\s*=\s*(\d+)", (COMMON / "Makefile").read_text(), re.M)[1]
        for name in ("VERSION", "PATCHLEVEL", "SUBLEVEL"))
    if original_version != "6.1.157":
        raise RuntimeError("Source version differs from 6.1.157: " + original_version)
    nova = WORK / "kernel_platform/KernelSU"
    archive(PINS["nova"]["repo"], PINS["nova"]["sha"], nova)
    # Supply local Git provenance for Nova's upstream version reporting.
    run("git", "init", "-q", nova)
    run("git", "fetch", "--depth=1", "https://github.com/" + PINS["nova"]["repo"] + ".git",
        PINS["nova"]["sha"], cwd=nova)
    run("git", "reset", "--mixed", "FETCH_HEAD", cwd=nova)
    (COMMON / "drivers/kernelsu").symlink_to("../../KernelSU/kernel")
    with (COMMON / "drivers/Makefile").open("a") as stream:
        stream.write("\nobj-$(CONFIG_KSU) += kernelsu/\n")
    with (COMMON / "drivers/Kconfig").open("a") as stream:
        stream.write('\nsource "drivers/kernelsu/Kconfig"\n')

    patch_repo = "https://github.com/cctv18/android_kernel_common_oneplus_sm8650/commit/"
    # Build SSG support without the upstream change that forces it as default.
    apply_patch(patch_repo + PINS["ssg_commit"] + ".patch", "ssg.patch", exclude=("block/elevator.c",))
    # Register explicitly: Nova already changed the driver's terminal context.
    apply_patch(patch_repo + PINS["rekernel_commit"] + ".patch", "rekernel.patch",
                exclude=("drivers/Kconfig", "drivers/Makefile"))
    drivers_config = COMMON / "drivers/Kconfig"
    driver_text = drivers_config.read_text()
    marker = driver_text.rfind("\nendmenu")
    if marker < 0 or 'source "drivers/rekernel/Kconfig"' in driver_text:
        raise RuntimeError("Unexpected driver Kconfig registration context")
    drivers_config.write_text(driver_text[:marker] +
                              '\nsource "drivers/rekernel/Kconfig"\n' + driver_text[marker:])
    with (COMMON / "drivers/Makefile").open("a") as stream:
        stream.write("\nobj-$(CONFIG_REKERNEL) += rekernel/\n")

    susfs = WORK / "susfs"
    archive(PINS["susfs"]["repo"], PINS["susfs"]["sha"], susfs)
    for source, dest in (("kernel_patches/fs", COMMON / "fs"),
                         ("kernel_patches/include/linux", COMMON / "include/linux")):
        shutil.copytree(susfs / source, dest, dirs_exist_ok=True)
    patch_file = susfs / "kernel_patches/50_add_susfs_in_gki-android14-6.1.patch"
    patch_file.write_text(adapt_susfs_for_nova(patch_file.read_text()))
    # Strict Git context matching supports unequal leading/trailing context.
    prefix = "--directory=" + COMMON.relative_to(PROJECT).as_posix()
    run("git", "apply", "--check", prefix, patch_file, cwd=PROJECT)
    run("git", "apply", prefix, patch_file, cwd=PROJECT)
    with (COMMON / "fs/Makefile").open("a") as stream:
        stream.write("\nobj-$(CONFIG_KSU_SUSFS) += susfs.o\n")

    patch_base = ("https://raw.githubusercontent.com/" + PINS["feature_repo"]["repo"] +
                  "/" + PINS["feature_repo"]["sha"] + "/")
    apply_patch(patch_base + "zram_patch/001-lz4.patch", "lz4.patch", git_patch=True)
    # New Oplus minmax.h also defines MIN/MAX. Keep the donor's own comparison
    # semantics under local names, without suppressing macro diagnostics.
    lz4hc = COMMON / "lib/lz4/lz4hc.c"
    lz4hc_body = lz4hc.read_text()
    for macro, comparison in (("MIN", "<"), ("MAX", ">")):
        definition = f"#define {macro}(a, b) ((a) {comparison} (b) ? (a) : (b))"
        if lz4hc_body.count(definition) != 1:
            raise RuntimeError("Unexpected LZ4 HC macro definition: " + macro)
        lz4hc_body = re.sub(r"\b" + macro + r"\b", "LZ4HC_" + macro, lz4hc_body)
    lz4hc.write_text(lz4hc_body)
    apply_patch(patch_base + "zram_patch/002-zstd.patch", "zstd.patch")
    # Preserve the existing workflow's VINTF-facing IPv6 NAT compatibility.
    # The actual compiler configuration is retained in the receipt separately.
    apply_patch(patch_base + "other_patch/config.patch", "vintf-config-display.patch")

    bbg = COMMON / "Baseband-guard"
    archive(PINS["bbg"]["repo"], PINS["bbg"]["sha"], bbg)
    (COMMON / "security/baseband-guard").symlink_to("../Baseband-guard")
    with (COMMON / "security/Makefile").open("a") as stream:
        stream.write("\nobj-$(CONFIG_BBG) += baseband-guard/\n")
    with (COMMON / "security/Kconfig").open("a") as stream:
        stream.write('\nsource "security/baseband-guard/Kconfig"\n')
    # Only the requested suffix is preserved. The source Makefile is unchanged.
    (COMMON / "scripts/setlocalversion").write_text(
        "#!/bin/sh\nprintf '%s\\n' '-android14-11-o-g00d81d97d759'\n")
    (COMMON / "scripts/setlocalversion").chmod(0o755)

    compiler = WORK / "clang"
    compiler.mkdir()
    compiler_package = DOWNLOADS / "clang-r487747c.tar.gz"
    receipt["compiler_archive_sha256"] = fetch(PINS["compiler_url"], compiler_package)
    with tarfile.open(compiler_package, "r:gz") as bundle:
        bundle.extractall(compiler, filter="data")
    configure()
    receipt["status"] = "prepared"
    receipt["kpm_implementation"] = "Nova built-in interface with matching KernelPatch ABI v2; no KPatch-Next"
    (DIST / "build-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


def make(*targets):
    env = os.environ.copy()
    env["PATH"] = str(WORK / "clang/bin") + os.pathsep + env["PATH"]
    run("make", "-j" + str(os.cpu_count()), "O=out", "ARCH=arm64", "LLVM=1",
        "LLVM_IAS=1", "CROSS_COMPILE=aarch64-linux-gnu-", *targets, cwd=COMMON, env=env)


def compile_kernel():
    run(WORK / "clang/bin/clang", "--version")
    make("olddefconfig")
    actual = parse_config(COMMON / "out/.config")
    stock = parse_config(ROOT / "reference/stock.config")
    requested = json.loads((DIST / "requested-config.json").read_text())
    failures = {key: {"wanted": value, "actual": actual.get(key, "n")}
                for key, value in requested.items()
                if key not in ("CONFIG_HEADERS_INSTALL",) and actual.get(key, "n") != value}
    critical = ["CONFIG_CFI_CLANG", "CONFIG_LTO_NONE", "CONFIG_ARM64_VA_BITS",
                "CONFIG_ARM64_4K_PAGES", "CONFIG_MODVERSIONS", "CONFIG_MODULES",
                "CONFIG_PREEMPT", "CONFIG_SECURITY_SELINUX", "CONFIG_ANDROID_VENDOR_HOOKS"]
    critical += [key for key in stock if key.startswith("CONFIG_F2FS_")]
    for key in critical:
        if actual.get(key, "n") != stock.get(key, "n"):
            failures[key] = {"stock": stock.get(key, "n"), "actual": actual.get(key, "n")}
    (DIST / "config-verification.json").write_text(json.dumps({
        "status": "failed" if failures else "passed", "failures": failures,
        "changes": {key: {"stock": stock.get(key, "n"), "built": value}
                    for key, value in actual.items() if value != stock.get(key, "n")}
    }, indent=2) + "\n")
    shutil.copy2(COMMON / "out/.config", DIST / "built.config")
    if failures:
        raise RuntimeError("Requested or stock-critical options were lost: " + json.dumps(failures))
    make("headers_install")
    # Surface compression and Nova integration errors before compiling all
    # unrelated stock drivers. Image reuses these same object files.
    make("lib/lz4/lz4hc.o", "drivers/kernelsu/")
    make("Image")
    release = (COMMON / "out/include/config/kernel.release").read_text().strip()
    if release != RELEASE:
        raise RuntimeError("Unexpected compiled kernel release: " + release)
    symvers = COMMON / "out/vmlinux.symvers"
    if not symvers.exists():
        symvers = COMMON / "out/Module.symvers"
    run(sys.executable, ROOT / "stock_abi.py", "verify",
        "--reference", ROOT / "reference/stock-abi.json", "--symvers", symvers,
        "--output", DIST / "abi-verification.json")
    shutil.copy2(symvers, DIST / "kernel.symvers")


def package():
    verified = {}
    for name in ("config-verification.json", "abi-verification.json"):
        report = json.loads((DIST / name).read_text())
        if report.get("status") != "passed":
            raise RuntimeError("Cannot package a candidate before this check passes: " + name)
        verified[name] = report
    library_versions = {}
    for name, source, prefix in (
            ("lz4", COMMON / "lib/lz4/lz4.h", "LZ4"),
            ("zstd", COMMON / "include/linux/zstd_lib.h", "ZSTD")):
        body = source.read_text()
        library_versions[name] = ".".join(re.search(
            rf"^#define {prefix}_VERSION_{part}\s+(\d+)", body, re.M)[1]
            for part in ("MAJOR", "MINOR", "RELEASE"))
        target = DIST / "source-review" / source.relative_to(COMMON)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    if library_versions != {"lz4": "1.10.0", "zstd": "1.5.7"}:
        raise RuntimeError("Compression library versions differ from the request: " + str(library_versions))
    image = COMMON / "out/arch/arm64/boot/Image"
    kernelpatch = WORK / "KernelPatch"
    archive(PINS["kernelpatch"]["repo"], PINS["kernelpatch"]["sha"], kernelpatch)
    bridge_headers = [COMMON / "drivers/kernelsu/extension/kpm/bridge.h",
                      kernelpatch / "kernel/patch/sukisu/supercall.h"]
    bridge_constants = {}
    for header in bridge_headers:
        constants = dict(re.findall(r"^#define (SUKISU_KPM_(?:SUPERCALL_MAGIC[23]?|ABI_VERSION))\s+(\S+)",
                                    header.read_text(), re.M))
        if len(constants) != 4 or constants.get("SUKISU_KPM_ABI_VERSION") != "2":
            raise RuntimeError("KPM requires complete ABI v2 framing constants: " + str(header))
        if bridge_constants and constants != bridge_constants:
            raise RuntimeError("Nova and KernelPatch bridge ABI mismatch")
        bridge_constants = constants
    run("aarch64-linux-gnu-gcc", "--version")
    run("make", "-j" + str(os.cpu_count()), "TARGET_COMPILE=aarch64-linux-gnu-", "kpimg",
        cwd=kernelpatch / "kernel")
    run("make", "-j" + str(os.cpu_count()), cwd=kernelpatch / "tools")
    tool = kernelpatch / "tools/kptools"
    kpimg = kernelpatch / "kernel/kpimg"
    patched = image.with_name("Image.nova-kpm")
    run(tool, "-p", "-s", "123", "-i", image, "-k", kpimg, "-o", patched)
    if patched.stat().st_size <= image.stat().st_size:
        raise RuntimeError("Nova KPM patched image did not grow")
    run(tool, "-l", "-i", patched)
    ak3 = WORK / "AnyKernel3"
    archive(PINS["ak3"]["repo"], PINS["ak3"]["sha"], ak3)
    shutil.copy2(patched, ak3 / "Image")
    shutil.copy2(ROOT / "anykernel.sh", ak3 / "anykernel.sh")
    receipt_path = DIST / "build-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    receipt.update(status="static_checks_passed", boot_tested=False,
                   built_image_sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
                   nova_kpm_image_sha256=hashlib.sha256(patched.read_bytes()).hexdigest(),
                   kernelpatch_image_sha256=hashlib.sha256(kpimg.read_bytes()).hexdigest(),
                   kpm_bridge_constants=bridge_constants,
                   library_versions=library_versions,
                   actual_config_sha256=hashlib.sha256((DIST / "built.config").read_bytes()).hexdigest(),
                   config_verification=verified["config-verification.json"]["status"],
                   module_abi_verification=verified["abi-verification.json"],
                   installation_requires="Pristine init_boot and a separately approved LKM-to-built-in transition")
    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")
    shutil.copy2(receipt_path, ak3 / "build-receipt.json")
    filename = "AnyKernel3_SukiSU_Nova_" + RELEASE + "_candidate.zip"
    path = DIST / filename
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
        for source in sorted(ak3.rglob("*")):
            relative = source.relative_to(ak3)
            if source.is_file() and relative.parts[0] in (
                    "META-INF", "tools", "Image", "anykernel.sh", "build-receipt.json", "LICENSE"):
                bundle.write(source, relative)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (DIST / "SHA256SUMS.txt").write_text(digest + "  " + filename + "\n")
    print(json.dumps({"artifact": filename, "sha256": digest, "boot_tested": False}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("prepare", "compile", "package"))
    args = parser.parse_args()
    {"prepare": prepare, "compile": compile_kernel, "package": package}[args.stage]()

