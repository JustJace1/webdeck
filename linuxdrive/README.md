# Linux Drive Reader

Browse a Linux drive (ext2, ext3, ext4) on Windows and copy files off it.
It only ever reads, so it can't damage the drive.

> **Windows may say "You need to format the disk before you can use it".
> Press Cancel.** Formatting erases the drive. Windows says this about every
> Linux drive, because it doesn't know the format.

## Run it

**Without Python:** GitHub ▸ Actions ▸ *linuxdrive* ▸ latest run ▸ Artifacts ▸
`LinuxDriveReader`. Unzip it and run the `.exe`. It isn't code-signed, so
SmartScreen may ask: *More info ▸ Run anyway*.

**With Python 3.9+ from python.org:** double-click `LinuxDriveReader.pyw`.

Windows asks for administrator rights, which reading a raw disk needs. If you say
no to the Python version, *Open image…* still works on disk image files.

Pick the drive on the left, double-click folders, select what you want
(Ctrl/Shift for several) and press **Copy to PC…**. Existing files are never
overwritten, and characters Windows doesn't allow in names become `_`.

## Limits

* Read-only: it can't save to, rename on or delete from the Linux drive.
* The drive doesn't get a letter in File Explorer; you browse it in this app.
* No Btrfs, XFS, F2FS, LVM, software RAID or LUKS-encrypted drives. They're listed, with the
  reason they can't be opened.
* Inside a copied folder, links to other folders are skipped (and reported).
