# FanARGB Light icon source

`fanargb-light-source.png` is the original transparent RGB fan artwork generated
for this application with the OpenAI image generation tool. It shows a front
view of a dark PC fan, seven broad curved blades, a luminous RGB ring and pale
cyan highlights, without text. The requested design emphasized a crisp
silhouette and recognition at small icon sizes.

The runtime `static/fanargb-light.png` is a 256 × 256 RGBA rendering of that
artwork. `static/favicon.ico` contains PNG-encoded 32-bit images at 16, 20, 24,
32, 40, 48, 64, 128 and 256 pixels. Only format conversion and downsampling were
applied after generation. All three binaries were recovered byte-for-byte from
their Git objects; the artwork was not regenerated during workspace recovery.

The PNG/ICO are used by the browser, QApplication, tray and native Windows EXE.
The source image is excluded from runtime packaging. The bundle verifier checks
PNG integrity, ICO sizes and non-overlapping payloads, and exact native PE icon
resource equality. Source hashes for the two runtime assets are asserted by the
icon acceptance test.
