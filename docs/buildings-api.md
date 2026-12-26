# Our own buildings: the console's API (#1181)

A layer over the county's footprints (`sizeup/cad/ownbuildings.py`). Everyone signed in reads; app admins change.
Ours have the outline id `buildings/own-<id>`; a county one is named by its `ref` (from `at`, or an earlier read).
The map's `buildings` layer (`/api/cad/gis/buildings`) is already merged: ours have feature id `own-<id>` and the
properties `ACTUAL_HEIGHT` (feet), `NAME`, `FLOORS`. The layer has no roof type, so none is stored.

## A building

`{id, ref, state, version, geometry, lat, lon, height_ft, floors, name, notes, addresses: [label], former: [label],
county: [ref], decision, created_by, created_at, updated_by, updated_at}`

- `state`: `live` | `provisional` (no outline yet) | `retired`; history only: `merged`, `split`, `released`, `undone`.
- `addresses`: the first is the building's address. `former`: removed from the list but still lead here.
- `decision`: null, or `{was: [{ref, geometry, height_ft}], now: [...]}`: the county changed under it.

## Reading (GET /api/cad/buildings...)

| path | answer |
|---|---|
| `?state=` (empty \| `live` \| `provisional` \| `retired` \| `decision` \| `all`) | `{buildings, decisions, gen, county_loaded}`; `provisional` adds `spots: [{lat, lon, points, documents}]`: added in the app "not on the map" |
| `/<id>` | `{building, gen}` |
| `/at?lat=&lon=` or `?ref=` | `{building, county, gen}`: ours, or `county: {ref, geometry, height_ft, addresses}`, or neither |
| `/history?id=` | `{changes: [{id, at, by, op, buildings, moved, undone_at, undone_by, can_undo}]}`, newest first, at most 200 |

## Changing (POST /api/cad/buildings/<op>)

A **target** is `{id, version}` (ours) or `{ref}` (a county building not yet changed).
**Fields**, all optional unless said: `geometry` (GeoJSON Polygon / MultiPolygon), `height_ft`, `floors`, `name`,
`notes`, `addresses` (text, "12 Example Ave, Town"; the whole list), `unlink` (addresses that must no longer lead
here), `lat`, `lon`. `null` clears `height_ft` / `floors`.

| op | body |
|---|---|
| `add` | fields; `geometry`, or `lat`, `lon` and `name` or `addresses` (provisional) |
| `edit` | target + fields. Giving a provisional one a `geometry` makes it live |
| `retire` | target |
| `restore` | `{id, version}` of a retired one |
| `merge` | `{sources: [target x 2..16], ...fields}`; no `geometry`: all their polygons |
| `split` | `{source: target, parts: [fields with geometry x 2..10]}` |
| `decide` | `{id, version, take: "ours" \| "theirs"}`; theirs: the county's is shown again |
| `undo` | `{change}` from the history; not an undo itself, and only the latest change still in force on those buildings |
| `preview` | `{op, ...that op's body}` (not `undo`): nothing written |

Answer: `{ok, change, buildings: [every building touched], moved: {points, documents}}`; `undo` adds `left` (rows
changed since, left as they are). Preview: `{preview, op, buildings, moves: [{kind, id, from, to}], follows: {points,
documents, notes, calls}}`; a building not made yet has `id: null` and `ref: "buildings/own--1"`, `own--2` ...

What follows a building: pre-plan points and documents are re-linked (`building_ref`). Premise notes, earlier calls
and address keys stay as written and are read from every address of the building. Only a split changes a row's address:
one standing in a part that does not list it.

## Errors

| status | body | when |
|---|---|---|
| 400 | `{error}` | bad field or geometry; the outline covers another building (merge instead); county layer not loaded |
| 403 | `{error}` | not an app admin |
| 409 | `{error, conflict: true, id?, version?}` | changed since it was read (ours, or the county's ref): read it again |

Limits: 16 polygons, 8 rings each, 500 points in all, no crossing edges, 4 to 200,000 m², within 1 km, in our area;
`height_ft` 3 to 1500; `floors` 1 to 120; `name` 80, `notes` 1000 characters; 20 addresses.
