# Lecture decks

A TA turns a lecture's slides into accessible circuits for their students, and shares one page.

1. **Add the slides.** Upload a PDF, or give a link: Google Slides, Google Drive and Dropbox share
   links are turned into their PDF download, and any direct PDF link works. The slides are rendered
   before the request answers.
2. **Find the circuits.** One job per slide asks the model where the diagrams are and adds a draft
   box around each logic circuit (`POST /lecture-decks/<id>/slides/<n>/detect`). The frontend starts
   a few at a time. Every figure the model sees is kept in the slide's
   `regions` with a `diagram_type` (the list in `backend/figure_kinds.py`: circuit, flowchart, tree, bt, ll,
   chart, table, equation, other_diagram, illustration, photograph, decorative) and a `context` (the slide's own title,
   caption or nearby text that explains the figure, kept to describe it later);
   only circuits get a box so far. Finding again replaces only untouched found boxes: boxes the TA drew
   or moved, and boxes already read or reviewed, stay.
3. **Fix the boxes.** The TA moves, adds and removes boxes and marks each slide checked
   (`PUT .../slides/<n>/boxes`).
4. **Read each box.** One job per box crops it and reads the circuit
   (`POST .../diagrams/<d>/process`), at most twice per box. When reading fails, the TA can enter
   the circuit by hand (`PATCH .../diagrams/<d>` with `json_data`).
5. **Review and confirm.** The TA corrects the title, short alt, long description and netlist
   (`PATCH .../diagrams/<d>`), then confirms (`POST .../diagrams/<d>/confirm`). Each confirmed
   diagram becomes its own circuit STEM image (see [circuits.md](circuits.md)), with its own `/p/`
   page, editor and long description.
6. **Share.** `PUT /lecture-decks/<id>/sharing` gives the deck a page at `/d/<slug>` listing each
   confirmed diagram with its title, short alt and a link to its `/p/` page.

Only the owner can use the `/lecture-decks` routes. Guests can't make decks.

## Tables (migration 0008)

| Table | Holds |
|---|---|
| `lecture_decks` | Owner, title, source (`upload` or `link`, the link, a display name), the slide-hash of the last import, where the TA is (`stage`), sharing (`is_published`, `visibility`, `public_slug`), `image_public`, the last source check and any re-pulled version waiting to be applied |
| `lecture_slides` | One row per slide: page number, its PNG in `stem_images`, size, a content hash and a difference hash, and the finding status |
| `lecture_diagrams` | One row per box: page, `kind` (`circuit` today), the box in 0 to 1000 slide coordinates, `origin` (found or drawn), status, `reviewed`, `attempts`, the crop in `stem_images`, what was read (`result_json`), and `flowchart_id` once confirmed |

On Supabase the tables get row-level security with no policies, like `stem_images`: only the API
reads them.

## Limits and safety

- **PDFs render in a child process** (`circuits/pdf_render.py`) that sets its own address-space,
  CPU and file-size limits before it loads the PDF library, and is killed after a timeout. Pages
  are rendered at `DECK_SLIDE_WIDTH` (1600 px) wide and at most `DECK_SLIDE_MAX_HEIGHT` (2400 px)
  tall. A PDF that hits a limit gets a readable 400. The PDF itself is never stored.
- **Small jobs.** Each model call is one job for one slide or one box, so on Cloud Run's inline
  mode every job fits in one request, and on an always-on worker the same endpoints just queue.
  A failed job marks its slide or box `error` with a message. A slide or box left `finding` or
  `processing` longer than `JOB_TIMEOUT_SECONDS` can be started again.
- **Bounded cost.** Each box is read at most twice; moving the box starts again. Decks have their
  own hourly allowance of model calls per person (`DECK_AI_CALLS_PER_HOUR`, 120), adding or
  re-pulling decks has another (`DECK_CREATES_PER_HOUR`, 20), and so does checking a linked deck
  for changes (`DECK_CHECKS_PER_HOUR`, 30). Allowances are counted from recent rows in the jobs
  table (`jobs/quota.py`), so they hold across Cloud Run instances. Rendering and checking run
  inside the request, so each adds a finished row (`render_lecture_slides`,
  `check_lecture_slides`) just to be counted.
- **Nothing dropped silently.** Confirming answers 409 and saves nothing when the circuit, the
  short alt or the long description is missing, and lists which (`missing`).
- **Separate images.** A confirmed diagram's STEM image gets its own copy of the crop, so editing
  or deleting that image never touches the deck's crop.
- **Crops stay private by default.** Confirmed diagrams follow the deck's sharing (reachable by
  link while the deck is shared, private otherwise). Students see the crops only when the owner
  turns on `image_public`.
- **Links.** Every hop of a link is checked: http(s) on the standard ports only, no user names or
  passwords, and every address the host resolves to must be public. The connection goes to the
  address that was checked (the host name is sent for TLS and as `Host`), so a DNS answer that
  changes between the check and the connection can't reach an internal service. At most 5
  redirects, `DECK_MAX_BYTES`, and `DECK_LINK_TIMEOUT_S` (20) per read. Deck links are fetched
  directly, not through `HTTP(S)_PROXY`.
- **Delete.** `DELETE /lecture-decks/<id>` removes the deck's slide and crop images. Confirmed
  diagrams stay in the owner's STEM images and are made private, because the page that shared them
  is gone.

## When the slides change

- `GET /lecture-decks/<id>/check` (link decks) renders the linked slides again and reports which
  slides with boxes changed. Cached for `DECK_CHECK_MINUTES` (10); `?force=1` checks now.
- `POST /lecture-decks/<id>/resync` pulls the new version (an uploaded PDF, or the link) and
  suggests where each slide with boxes went: exact look-alikes first, then near look-alikes (an
  edited slide), then the same page number. Nothing changes yet.
- `POST /lecture-decks/<id>/resync/apply` with the (possibly corrected) mapping switches to the new
  slides. Boxes on unchanged slides keep everything, including confirmation. Boxes on a changed
  slide move with it and are read again. Boxes whose slide is gone are removed (their confirmed
  STEM images are kept). `find_on` lists new slides to look for circuits on.
  `DELETE /lecture-decks/<id>/resync` discards a pulled version.

## Relation to backend PR #5 (slide decks)

Backend PR #5 proposes slide decks for flowcharts: tables `slide_decks` and `deck_diagrams`, routes
under `/decks`, also as migration `0008`. Its frontend pages are already in `main`. Lecture decks
use their own names (`lecture_*`, `/lecture-decks`, `/d/<slug>`) so the two don't collide.

If the maintainers approve #5, the two can become one feature:

- `lecture_diagrams.kind` exists for this: flowchart boxes can be read with the existing image
  pipeline and confirmed into `flowchart` rows the same way circuits are.
- Whichever migration merges second is renumbered (`0009`, `down_revision = "0008"`).
- The frontend's slide-deck link on /create currently points to the lecture deck workspace; that is
  one line to switch back.
