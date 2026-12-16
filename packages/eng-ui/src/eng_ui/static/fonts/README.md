# Bundled fonts

The three families of the owner's Penpot library, as WOFF2 files, so the interface looks the same offline and on a
computer where they are not installed. Only the weights the tokens use are kept.

| Family | Weights | Subsets | Source (npm) | License |
|---|---|---|---|---|
| IBM Plex Sans Arabic | 400, 700 | arabic, latin, latin-ext | `@fontsource/ibm-plex-sans-arabic` 5.3.1 | SIL OFL 1.1, `OFL-IBM-Plex-Sans-Arabic.txt` |
| IBM Plex Mono | 400, 700 | latin, latin-ext | `@fontsource/ibm-plex-mono` 5.3.2 | SIL OFL 1.1, `OFL-IBM-Plex-Mono.txt` |
| Source Serif 4 | 600 | latin, latin-ext | `@fontsource/source-serif-4` 5.3.2 | SIL OFL 1.1, `OFL-Source-Serif-4.txt` |

`fonts.css` holds one `@font-face` rule per file, copied from the packages' own CSS with the `unicode-range` of each
subset, so the browser loads a file only when the text needs it. The OFL allows bundling the fonts with software; the
license text travels with them and the font names are unchanged.

These are third-party files committed to the repository. AGENTS.md A11 lists vendor binaries; whether fonts count, and
whether they stay here or move to a release asset, is the owner's decision.
