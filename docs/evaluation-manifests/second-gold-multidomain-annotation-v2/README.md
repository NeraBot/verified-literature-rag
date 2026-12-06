# Second Gold MR-FLOUR Fifth-Paper Supplement v2

Status: Codex round frozen; Claude and human adjudication pending. This is not gold.

This versioned supplement extends, but does not alter, the frozen four-paper
source manifest and annotation package. It adds the 15-page MR-FLOUR robotics
paper as a fifth, user-requested stress source.

The PDF is an Elsevier all-rights-reserved copy. It is local-only, ignored by
git, and must not be redistributed in an alpha package or public benchmark.
Its canonical local filename and SHA-256 are recorded in the v2 source
manifest. The original PDF is the only annotation authority.

## Separation

- `codex-sealed/codex-round-mr-flour-v1.json` is Codex's independent round.
  Do not give it to Claude before Claude's round is frozen.
- Give Claude only `claude-handoff/`, the v2 source manifest, and the original
  MR-FLOUR PDF.
- Open `human-adjudication/` only after Claude's returned JSON is frozen and
  checksummed.

Coverage includes material claims, all 16 numbered figures and captions, all
11 numbered tables and captions, all 11 numbered equations, and both
algorithms. Formula and algorithm notation is linearized in Unicode where a
JSON string cannot reproduce two-dimensional typesetting; page images remain
authoritative.
