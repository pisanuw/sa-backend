# Logic circuits

A digital logic circuit is a STEM image type, `circuit`. A photo, screenshot or drawing of a circuit
is read into a **netlist** (its inputs, gates and blocks, and outputs) by an AI model. Every other
view is then built from the netlist in code:

| View | Built by | What it is |
|---|---|---|
| Connections | `circuits/ir.py`, `circuits/graph.py` | Each part, what feeds it and what it feeds |
| Expressions, truth, state and timing tables | `circuits/logic.py` | Boolean expressions per output; truth tables up to `CIRCUIT_TRUTH_TABLE_MAX_INPUTS` (6) inputs; state and timing tables for sequential circuits |
| Tactile schematic and key | `circuits/tactile.py` | Two SVG pages checked against the tactile schematics style guide, with braille drawn as dots at NLS sizes (no braille font needed) |
| CircuiTikZ source | `circuits/circuitikz.py` | LaTeX for the schematic; `circuits/render.py` compiles a preview when a TeX engine is installed |
| Long description | `circuits/describe.py` | The five StemAccess sections, written by the model, with a template fallback |

Ported from the CSE 482 capstone (Circuit Access). The package has no Flask imports.

## How a circuit is stored

A circuit is a `flowchart` row with `flowchart_type = "circuit"`, so sharing, `/p/` links, the
dashboard, Browse, the image store and long descriptions work as they do for every STEM image.
`json_data` holds:

```json
{
  "nodes": [...], "edges": [...],
  "circuit": {
    "version": 1,
    "netlist": {...}, "ir": {...}, "validation": {...}, "logic": {...},
    "latex": {...}, "tactile": {...}, "render": {...}, "description": {...}, "meta": {...}
  }
}
```

`nodes` and `edges` are a projection in the flowchart shape, so code that only knows flowcharts
(lists, the navigable view) still shows something sensible.

On every create and update (`POST /flowcharts`, `PUT /flowcharts/<id>`) the server keeps only the
netlist and the description text from the client and **rebuilds everything else** from the
netlist (`circuits/storage.py`, `prepare_for_save`). A tampered tactile SVG, LaTeX document or
truth table is never stored. A bad netlist is a 400 with a `problems` list. Limits: 32 inputs,
100 gates and blocks, 32 outputs, 64 KB of netlist JSON, and Boolean expressions over 2,000
characters are shown by name only.

A circuit can't change into another type, other types can't become a circuit, and guests can't
save circuits.

## Endpoints

| Route | Does |
|---|---|
| `GET /circuits/options` | Public. `available`, `model`, `render` (a TeX engine is installed), `types` (part types) and `max_image_bytes`. The create page shows circuits only when `available` is true. |
| `POST /jobs/process-circuit` | Signed in. Multipart `file`: PNG, JPEG, WebP or GIF up to `MAX_CIRCUIT_IMAGE_BYTES` (10 MB). Runs a `process_circuit` job. |
| `POST /flowcharts/<id>/circuit/edit` | Owner. `{instruction, netlist?}`: change the circuit in words. Runs an `edit_circuit` job on the saved netlist, or on the editor's unsaved one. |
| `POST /circuits/preview` | Signed in. `{json_data, flowchart_id?}`: every view rebuilt from an edited netlist, without saving and without a TeX compile. |

Both jobs finish with `{json_data, title, short_alt, summary, long_description_sections,
warnings}`, the fields the create page and editor fill in. The image is never returned and is
dropped from the job row when the job ends (`jobs/retention.py`). Nothing is saved until the person
saves through `POST` or `PUT /flowcharts`.

Reading and changing share an hourly allowance per person (`CIRCUIT_JOBS_PER_HOUR`, 30), counted
from that person's `process_circuit` and `edit_circuit` rows in the jobs table in the last hour
(`jobs/quota.py`), so it holds across Cloud Run instances.
Images that decode to more than 40 megapixels are refused before decoding.

## The model

Circuits default to **Claude Haiku 5.5 through OpenRouter** (`anthropic/claude-haiku-5.5`). That
is the model we tested the most with these prompts, not a requirement. Set `LLM_MODEL_CIRCUIT` to
any OpenRouter model that accepts images and structured outputs.

- Calls go through `backend/llm.py`'s `structured_completion()` and need
  `ACCESSFLOW_OPENROUTER_API_KEY`. Without it, circuits report that no AI model is configured.
- `CIRCUIT_EXTRACT_EFFORT` (`medium`) and `CIRCUIT_DESCRIBE_EFFORT` (`low`) set the reasoning effort
  sent to OpenRouter. `CIRCUIT_EXTRACTION_RETRIES` (1) re-asks once when the netlist fails validation.
- If the description call fails, a template description is used and the result carries a warning.

## Rendering (optional)

`circuits/render.py` looks for `tectonic`, `pdflatex` or `lualatex` (`TEX_ENGINE` picks one;
`CIRCUITS_RENDER=off` turns rendering off). pdflatex and lualatex run with `-no-shell-escape`, and
every compile has a timeout. TeX and the PDF-to-SVG converter run with a minimal environment
(`PATH`, `HOME`, locale, TeX and Tectonic cache settings, certificate paths), so they never see the
AI keys or `DATABASE_URL`; add names to `TEX_ENV_PASSTHROUGH` (comma-separated) if a deployment
needs more, such as `HTTPS_PROXY`. A failed compile is logged on the server and the page says only
that the preview could not be compiled. With no engine, the LaTeX view shows the source only and
says why. The preview is kept across saves while the netlist is unchanged.

The Docker image installs Tectonic, so Cloud Run instances can render previews. The Dockerfile does three things:

- Downloads one pinned release (`TECTONIC_VERSION`) and checks it against `TECTONIC_SHA256`; the build
  stops if they differ. To upgrade, download the new release's `x86_64-unknown-linux-musl` tarball,
  run `shasum -a 256` on it, and update both values.
- Sets `TECTONIC_CACHE_DIR=/opt/tectonic-cache`.
- After `COPY . .`, runs `python -m backend.circuits.render`, which compiles a sample with every kind
  of part. That fills the package cache, so a running instance never downloads TeX packages, and it
  fails the build if nothing can be rendered.

The image is larger and the build slower than before (Tectonic and its package cache). A laptop with no TeX
still works: the page shows the CircuiTikZ source only. Check a deployment with `GET /circuits/options`:
`render` is `true` when an engine is installed.

## Local development and tests

`CIRCUITS_MOCK=1` uses an offline model that always "sees" a half adder (and boxes whatever is
drawn on a slide). It can't change circuits in words. It is refused when `K_SERVICE` is set, like
`AUTH_MODE=dev`.

Add `CIRCUITS_MOCK=1` to the contributor `.env` from the README (Option A), start the app with
`.venv/bin/python -m backend.app`, and the circuit path on /create works with no key. Tests:

```bash
.venv/bin/python -m unittest tests.test_circuit_jobs tests.test_circuit_type -v
```
