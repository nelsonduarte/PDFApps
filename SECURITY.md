# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| Latest  | Yes       |
| Older   | No        |

Only the latest release receives security updates. Please upgrade before reporting.

## Reporting a vulnerability

**Do not open a public issue for security vulnerabilities.**

Instead, use one of these methods:

1. **GitHub Private Vulnerability Reporting** (preferred)
   Go to [Security > Advisories > New draft advisory](https://github.com/nelsonduarte/PDFApps/security/advisories/new) and submit your report privately.

2. **Email**
   Contact the maintainer directly via the email address listed on the [GitHub profile](https://github.com/nelsonduarte).

### What to include

- Description of the vulnerability
- Steps to reproduce
- Affected version(s)
- Potential impact

### Response time

- **Acknowledgement**: within 48 hours
- **Fix or mitigation**: within 7 days for critical issues, 30 days for others

## Scope

PDFApps is a desktop application that runs entirely offline. The main attack surface is maliciously crafted PDF files. Network-related vulnerabilities apply only to these two parts:

- **The in-app updater**, on direct installs: the macOS disk image, the Linux tar.gz and copies installed with the older Windows installer. It asks the GitHub Releases API over HTTPS whether a newer version exists. A downloaded update is used only if it matches the SHA256 checksum published in the release notes; it is refused when that checksum is missing or the download URL is not HTTPS. Microsoft Store, Snap and AUR installs skip the updater, because the platform updates them.
- **The older Windows installer**, `PDFAppsSetup.exe`. It is no longer offered for download, but it still runs when a copy installed with it updates itself. If you choose to install them, it downloads Tesseract and Ghostscript, each checked against a SHA256 checksum pinned in the installer, and the OCR language files over HTTPS from the Tesseract project's `tessdata` repository on GitHub. The language files are not checked against a checksum, and the download follows that repository's main branch, not a fixed version.

## Known limitations

### Decrypted temporary copies left by Compress after closing or an abrupt exit

To compress an encrypted PDF, the Compress tool works on decrypted temporary copies. All of them, Ghostscript's own scratch files included, are made in one folder per operation, `pdfapps-compress-*`, inside the system's temporary folder (`%TEMP%` on Windows, usually `/tmp` on Linux). The folder is deleted when the operation ends, whether it succeeds, fails or is cancelled, provided that nothing is still using it. On a cancel, and when Ghostscript runs past its time limit, Ghostscript is told to stop and given a few seconds to exit; a Ghostscript still running after that can keep the folder from being deleted (measured with a stand-in that outlived the request). The folder then stays, with what Ghostscript writes in it, and the only sign of it is a warning naming the folder in the application's log, `pdfapps.log`, next to the settings file. If the application dies abruptly in the middle of it (killed process, power loss), the folder and the copies in it stay there, and the next start does not remove them. If Ghostscript is running at that moment, it is not stopped with the application: it carries on and finishes its copy in the same folder.

Closing the application normally while Compress is working can leave the folder too. Compress is told to stop and given about 2 seconds; a step that takes longer ends with the application, before the folder is deleted. The next start does not remove it, and the log does not say so (measured on Windows and Linux).

Who else can open that folder:

| System | Who else |
|--------|----------|
| Windows | SYSTEM and Administrators: the folder has its own restricted access list, which the files in it inherit |
| Linux | root: the folder has mode 0700, whatever the mode of the files in it |
| Linux, Snap | Not measured. The Snap runs under strict confinement, where snapd gives the application a private `/tmp` of its own; where that is on the host, and who can open it there, was not measured |
| macOS | Not measured. The folder is made in the same way as on Linux |

Measured on Windows 11 and Ubuntu 26.04 with Python 3.14, the version the Windows build uses. On Windows the restricted access list comes from Python itself (its fix for CVE-2024-4030); run from source with a Python that lacks that fix, the folder inherits the access list of the temporary folder instead.

The `pdfapps-compress-*` folder is new in version 1.15.3. Up to version 1.15.2, Compress made its temporary files directly in the system's temporary folder, one loose file per pass, decrypted copies of an encrypted source included. On Linux, the copy saved by PyMuPDF was measured with mode 0644, readable by other users; on Windows, the files inherited the access list of `%TEMP%`.

This limit is accepted for version 1.15.3. A later version is meant to remove these folders at startup. Until then, after such an exit or close, delete the `pdfapps-compress-*` folders in the temporary folder by hand.

### Unsaved results left in the temporary folder

This describes version 1.15.4; what was different before is at the end.

Until you save it, a tool's result is a file in a `pdfapps_*` folder inside the system's temporary folder (`%TEMP%` on Windows, `$TMPDIR` on macOS, usually `/tmp` on Linux). In a copy installed from the Microsoft Store or the Snap, that may be a private folder; this was not measured. Made from an encrypted PDF, the result can be a decrypted copy. These folders are deleted once no tab has an unsaved result left, and at the latest when the application closes. A result open in the editor with edits not applied yet stays until the editor leaves it or the application closes. A folder can still be there after that in these cases:

- **Something still has the file open**, usually another program, and Windows refuses to delete it. The application tries again, the last time when it closes.
- **On Windows, a tool is still working when the application closes**, or a page of the result is still being drawn, and does not finish within the few seconds it is given. What is still open then stays: the file being written or drawn and, with some tools, the one being read. Compress also has a work folder of its own, which can stay on Linux as well: see the section above.
- **You saved a file of your own in the folder.** Split, OCR, Convert and Merge can suggest it for their output when the open document is an unsaved result. Save elsewhere: the folder is normally deleted with everything in it, and only in some cases, such as a file open in PDFApps at that moment, is your file left there.
- **The application dies abruptly** (killed process, power loss) **or restarts to change the language**. The next start does not remove the folder.

In the first two cases, `pdfapps.log` has a line naming the folder.

The folder is made in the same way as the one Compress uses, so the table above should apply to it; this folder was not measured separately.

Up to version 1.15.3, a folder that could not be deleted at once was not tried again, and the log said nothing. On Windows this also happened when the application itself still had the file open: when a result was discarded by closing its tab or the application (measured in 1.15.2 and 1.15.3), and when it was saved while the editor had it open (measured in 1.15.3).

To remove what was left, close PDFApps and look inside each `pdfapps_*` folder in the temporary folder. Copy anything you want to keep, such as an unsaved result or a file you saved there, to another place, and then delete the folders.
