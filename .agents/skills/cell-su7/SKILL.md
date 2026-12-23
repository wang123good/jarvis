---
name: cell-su7
description: Rebuild scientific images or approved SVGs as editable PowerPoint or Illustrator artwork using the bundled cell_su7 component. Use for scientific figure reconstruction and editable PPTX/AI output.
---

# JARVIS cell_su7 entry

Read `docs/cell-su7.md` from the project root, then the actual component skill at `integrations/cell_su7/plugins/cell_su7/skills/cell_su7/SKILL.md` and the references needed for the selected backend. Paths in that upstream skill are relative to its own directory, including the sibling `cell_no_ai` dependency. These project-relative paths refer to this JARVIS checkout.

Use the isolated runtime through `python scripts/cell_su7.py doctor --json` and `python scripts/cell_su7.py draw ...`. The wrapper does not run an installer or synchronize dependencies. Approved SVG conversion can run offline. Image recognition requires the upstream workflow, credentials, cost checks and specific user authorization; installing the component does not authorize uploading an image or spending credits.

Upstream's automated dependency updater changes installed files. Keep this bundled snapshot fixed: run the updater only against an explicitly selected local installation outside the tracked component, and record its revision before a new image request. Never silently update the vendored snapshot or modify tracked files while drawing. Source changes are separately reviewed and tested integration changes.

Preserve original images and existing artwork. Report exactly which output and backend were tested. File generation does not establish PowerPoint/Illustrator desktop playback or macOS validation. Do not copy upstream example wake/thread arguments into commands without authorization for that actual conversation.
