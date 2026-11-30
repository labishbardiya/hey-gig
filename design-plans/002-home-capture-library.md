# Capture on Home and build PDFs in Library

Written against fb222dd and the local companion changes.

The Android companion embeds gig/hud.html. Scanner puts manual capture, OCR
settings, and PDF export together, while Library currently lists saved PDFs.
The user selected a manual capture button below Home's live view and photo
selection in Library.

Reuse the Dusk disclosure, camera route, and controls. Show automatic QR
results without opening them. Put capture and Library access in one Home
disclosure. In Library show photo analysis, an uncertain-image state, and a
PDF builder with explicit photo and paper modes. Reuse the existing PDF list
for generated documents.

Verify a capture from a changing feed, automatic text analysis, photo order,
paper-crop rejection, and searchable PDF save. Keep capture off after a camera
privacy change. Leave manual OCR settings on the Mac technical HUD.
