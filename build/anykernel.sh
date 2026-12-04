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
RAMDISK_COMPRESSION=auto
PATCH_VBMETA_FLAG=0
NO_MAGISK_CHECK=1
. tools/ak3-core.sh
[ "$(getprop ro.product.model)" = "PJX110" ] || abort "Only OnePlus Ace 3 Pro PJX110 is supported."
[ "$(getprop ro.build.display.id)" = "PJX110_16.0.5.1301(CN01)" ] || abort "System build differs from the captured reference."
[ "$(uname -r)" = "6.1.157-android14-11-o-g00d81d97d759" ] || abort "Running kernel differs from the reference."
if grep -Eq '^(ksu|kernelsu) ' /proc/modules; then
  abort "Existing LKM root detected. Complete the approved init_boot transition before installation."
fi
[ -x /data/adb/ksud ] || abort "Nova userspace must be prepared before installation."
ui_print "Nova AK3 candidate: static checks only; no prior boot validation."
ui_print "Target: boot on the active slot. SSG available; stock scheduler remains default."
split_boot
if [ -f split_img/ramdisk.cpio ]; then
  unpack_ramdisk
  write_boot
else
  flash_boot
fi
/data/adb/ksud module install "$AKHOME/kpn.zip" || abort "KPatch-Next module installation failed."

