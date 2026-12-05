# Third-party notices

## Source Sans 3 — SIL Open Font License 1.1

The distributed `source-sans-3-400.ttf`, `source-sans-3-500.ttf` and `source-sans-3-600.ttf` are unchanged copies of the existing Adobe Source Sans 3 assets. Their embedded metadata identifies Adobe, copyright 2023, Reserved Font Name “Source”, and the OFL license URL. Weight metadata is 400, 500 and 600 respectively. Only the three required font weights are distributed.

Copyright 2010–2024 Adobe, with Reserved Font Name “Source”. The complete upstream license accompanies the fonts in `dashboard/fonts/LICENSE.md`. It permits bundling, embedding and redistribution with the copyright and license retained; the font cannot be sold alone. Font binaries have not been renamed internally or modified. These files remain under OFL, not MIT.

Primary sources checked for this release:

- [Adobe’s source repository](https://github.com/adobe-fonts/source-sans).
- [Adobe’s complete license](https://github.com/adobe-fonts/source-sans/blob/release/LICENSE.md).
- Original asset provenance is retained in `dashboard/fonts/SOURCE.txt`.

The CSS alias `Work` remains for compatibility, but points to Source Sans 3. It does not mean Work Sans is distributed.

## Excluded fonts

The original `regular.woff2`, `medium.woff2` and `semibold.woff2` identify themselves as OpenAI Sans by Dinamo Typefaces. Their embedded license prohibits redistribution. No permission was established to publish them, so all three binaries are excluded from this release and all CSS/static routes point to licensed TTF assets instead. No private-font files are included in the brand pack or archives.

## Junction branding

The supplied approved Junction SVG, PNG, ICO and ICNS files are copied unchanged into `assets/brand`; web assets remain in `dashboard`. They are provided as the project owner’s supplied brand assets and included under the adopted project MIT license. Third-party font rights are separately verified above.

## External software and services

Python, Node, Docker, Codex CLI, Microsoft Edge, n8n, Google and Meta are external dependencies/services, not vendored into this source distribution. Their own licenses, account requirements and service terms apply. The pinned npm package `@openai/codex@0.159.0` was confirmed available from the public npm registry and declares Apache-2.0. Codex is installed separately (or during the optional Docker build); the application does not redistribute its authentication or grant access to its services. n8n imports are workflow definitions, not a copy of n8n.

Frontend SVG icons are inline paths from the inspected source. No separate icon package or package-level attribution was present in the selected source. The owner has adopted MIT for the project source and supplied branding; this grant does not replace any applicable third-party license.
