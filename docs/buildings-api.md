# Our own buildings: the console's API (#1181)

A layer over the county's footprints (`sizeup/cad/ownbuildings.py`). Everyone signed in reads; app admins change.
The console's one place for them is Search, **Site information** (`/cad#search?tab=site`, `static/bldg-edit.js`).
Ours have the outline id `buildings/own-<id>`; a county one is named by its `ref` (from `at`, or an earlier read).
The map's `buildings` layer (`/api/cad/gis/buildings`) is already merged: ours have feature id `own-<id>` and the
properties `ACTUAL_HEIGHT` (feet), `NAME`, `FLOORS`. The layer has no roof type, so none is stored.

## A building

`{id, ref, state, version, geometry, lat, lon, height_ft, floors, name, notes, addresses: [label], former: [label],
county: [ref], decision, created_by, created_at, updated_by, updated_at}`

- `state`: `live` | `provisional` (no outline yet) | `retired`; history only: `merged`, `split`, `released`, `undone`.
- `addresses`: the first is the building's address. `former`: removed from the list but still lead here.
- `decision`: null, or `{was: [{ref, geometry, height_ft}], now: [...], disappear: [label]}`: the county changed under it (`disappear`: see `decide`).

## Reading (GET /api/cad/buildings...)

| path | answer |
|---|---|
| `?state=` (empty \| `live` \| `provisional` \| `retired` \| `decision` \| `all`) | `{buildings, decisions, gen, county_loaded}` (right after a county refresh `decisions` can lag by the rebuild); `provisional` adds `spots: [{lat, lon, points, documents}]`: added in the app "not on the map" |
| `/<id>` | `{building, gen}` |
| `/at?lat=&lon=` or `?ref=` | `{building, county, gen}`: ours, or `county: {ref, geometry, height_ft, addresses}`, or neither |
| `/at?where=<address>` | `{buildings, county, how, gen}`: what a call at that address would light, ours and county ones (as `county` above); empty for an address the map doesn't know. `how`: `address`, `nearest` ... |
| `/history?id=` | `{changes: [{id, at, by, op, buildings, moved, undone_at, undone_by, can_undo}]}`, newest first, at most 200 |

## Changing (POST /api/cad/buildings/<op>)

A **target** is `{id, version}` (ours) or `{ref}` (a county building not yet changed).
**Fields**, all optional unless said: `geometry` (GeoJSON Polygon / MultiPolygon), `height_ft`, `floors`, `name`,
`notes`, `addresses` (text, "12 Example Ave, Town"; the whole list), `unlink` (addresses that must no longer lead
here), `lat`, `lon`. `null` clears `height_ft` / `floors`.

| op | body |
|---|---|
| `add` | fields; `geometry`, or `lat`, `lon` and `name` or `addresses` (provisional); `key` (below) |
| `edit` | target + fields. Giving a provisional one a `geometry` makes it live |
| `retire` | target |
| `restore` | `{id, version}` of a retired one |
| `merge` | `{sources: [target x 2..16], ...fields}`; no `geometry`: all their polygons |
| `split` | `{source: target, parts: [fields with geometry x 2..10]}` |
| `decide` | `{id, version, take: "ours" \| "theirs"}`; theirs: the county's is shown again. `ours` is refused when a `now` outline reaches well beyond ours (below) |
| `undo` | `{change}` from the history; not an undo itself, and only the latest change still in force on those buildings |
| `preview` | `{op, ...that op's body}` (not `undo`): nothing written |

Answer: `{ok, change, buildings: [every building touched], moved: {points, documents}}`; `undo` adds `left` (rows
changed since, left as they are). Preview: `{preview, op, buildings, moves: [{kind, id, from, to}], follows: {points,
documents, notes, calls}}`; a building not made yet has `id: null` and `ref: "buildings/own--1"`, `own--2` ...

**A retried add.** Send `key` (any new text to 64 characters, one per building the person makes) with `add`, and the
same one on every retry. A repeat answers with that building and `repeat: true` and makes nothing.

**A split's addresses.** Each address of the source has to be listed by a part (or be in `unlink`). One with its own
address point inside exactly one part is that part's without saying. A lot's address is never guessed: the answer is
400 `{error, assign: [label]}`; ask which part has each and send again with `addresses` on the parts. A part takes the
source's name, notes, height and floors unless it gives its own (`""` or `null` clears).

**Keeping ours.** Where the county's outline would take ground, an address or an earlier county building that ours
does not cover (fused with a neighbour, however small), `ours` would hide it: the answer is 400 `{error, disappear:
[label]}` (`disappear` can be empty). Offer **Merge** (`merge` with our building and `{ref}` of the `now` outline) or
**Draw out** (`edit` with a `geometry` that takes it in), or `theirs`. Either of the first two settles the decision; an
outline drawn only part of the way leaves it listed, with the county's still shown.

What follows a building: a pre-plan point or document is read with the building of ours it lies in (`building_ref`),
else the county's it names; a retired one's read with none. A call at any address of a live building of ours shows what
stands in it, besides what is keyed to that address. A split changes no row. An undo (and `take: "theirs"`) re-keys what
was added since, where it stands in a building without its address (never what a person filed on a call). A new point is keyed as without our buildings (the
county's lot) wherever the county has a building in reach; `building.label` is ours all the same. Premise notes and earlier calls stay as
written and are read from every address of a live building, except an address that two buildings of ours list.

Notes, points and documents in the outline a place is in show at every address in it (`sizeup/cad/atbuilding.py`); one
filed under an address our building doesn't list is shown with that address (`at_address`), never as critical.

A county building is hidden only while it is the outline that was put under ours. One the county redraws much
differently, fuses with its neighbours or adds there is shown as well, with a `decision`.

## Errors

| status | body | when |
|---|---|---|
| 400 | `{error}` | bad field or geometry; the outline covers another building (merge instead); an undo where a newer building stands; more addresses or notes than the limit after a merge; county layer not loaded |
| 400 | `{error, assign: [label]}` | a split that can't tell which part has an address |
| 400 | `{error, disappear: [label]}` | `decide` `ours` would hide county ground beyond ours |
| 403 | `{error}` | not an app admin |
| 409 | `{error, conflict: true, id?, version?}` | changed since it was read (ours, or the county's ref): read it again |

Limits: 16 polygons, 8 rings each, 500 points in all, no crossing edges, holes inside their outline, 4 to 200,000 m², within 1 km, in our area;
`height_ft` 3 to 1500; `floors` 1 to 120; `name` 80, `notes` 1000 characters; 200 addresses (nothing is ever cut to fit).
The limits are the same for a drawn outline and for a merge's.
