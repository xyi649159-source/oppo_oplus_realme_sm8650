### AnyKernel3: Ace 3 Pro Nova candidate; independently approve installation.
properties() { '
kernel.string=SukiSU Nova | Ace 3 Pro | 6.1.157-android14-11-o-g00d81d97d759
do.devicecheck=1
do.modules=0
do.systemless=0
do.cleanup=1
do.cleanuponabort=0
device.name1=OP5D06L1
supported.versions=16
'; }
BLOCK=boot
IS_SLOT_DEVICE=auto
SLOT_SELECT=active
RAMDISK_COMPRESSION=auto
PATCH_VBMETA_FLAG=0
NO_MAGISK_CHECK=1
. tools/ak3-core.sh
[ "$(getprop ro.product.model)" = "PJX110" ] || abort "Only OnePlus Ace 3 Pro PJX110 is supported."
[ "$(getprop ro.build.display.id)" = "PJX110_16.0.5.1301(CN01)" ] || abort "System build differs from the captured reference."
[ "$(uname -r)" = "6.1.157-android14-11-o-g00d81d97d759" ] || abort "Running kernel differs from the reference."
slot_suffix=$(getprop ro.boot.slot_suffix)
case "$slot_suffix" in _a|_b) ;; *) abort "Unknown active slot." ;; esac
[ "$SLOT" = "$slot_suffix" ] || abort "AK3 selected a different slot."
boot_path="/dev/block/by-name/boot$slot_suffix"
[ "$(readlink -f "$BLOCK")" = "$(readlink -f "$boot_path")" ] || abort "Unexpected target boot partition."
boot_hash=$(sha256sum "$boot_path" | cut -d ' ' -f 1)
[ "$boot_hash" = "10021666724f7865aa2caefd06f3b20bf7d5b61446870ca48e10bed3248d858f" ] || abort "Active boot differs from the verified stock image."
init_boot_path="/dev/block/by-name/init_boot$slot_suffix"
[ -b "$init_boot_path" ] || abort "Active init_boot partition is unavailable."
init_boot_hash=$(sha256sum "$init_boot_path" | cut -d ' ' -f 1)
[ "$init_boot_hash" = "9c7dd512b01f27b2bcf3172dde12afb14544cbdff60345d1f845ed07e0941631" ] || abort "Restore the verified stock init_boot in the approved transition before installing a built-in kernel."
if grep -Eq '^(ksu|kernelsu) ' /proc/modules; then
  abort "Existing LKM root detected. Complete the approved init_boot transition before installation."
fi
[ -x /data/adb/ksud ] || abort "Nova userspace must be prepared before installation."
ui_print "Nova AK3 candidate: static checks only; no prior boot validation."
ui_print "Target: boot on the active slot. SSG available; stock scheduler remains default."
split_boot
flash_boot

