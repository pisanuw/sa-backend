# STEM image kinds

Every STEM image is one `flowchart` row, and `flowchart_type` says what kind it is. Most kinds
(`flowchart`, `tree`, `bt`, `ll`, `arr`, `2arr`) keep the nodes and edges the editors write. Three
kinds have a `json_data` shape of their own, checked on every save, and a saved image can never change
into or out of one of them:

| `flowchart_type` | `json_data` | Checked by |
|---|---|---|
| `circuit` | a netlist; every derived view is rebuilt on the server | `backend/circuits/storage.py` (see `docs/circuits.md`) |
| `chart` | `{"dataset": {columns, rows, name}, "config": {...}, "spec"?: {...}}` | `chart_validation.clean_chart_json` |
| `described` | always `{}`: only the title, short alt text and long description | nothing to check |

They all use the same fields as any STEM image: `title`, `short_alt`, `summary` (the long
description), the original picture and `image_public`, and `sharing` (`public`, `link`, `private`).
So the same `/p/<slug>` page, sharing rules and Browse listing apply.

The code is in `backend/image_types.py` (the kinds) and `json_data_for_type` and `type_change_error`
in `backend/routes/api.py`. Guests can save only the ordinary kinds.

The older `charts` table and `/charts` routes still exist and are unchanged; so do long descriptions.
Moving them into STEM image rows, with their links kept working, is a separate step.
