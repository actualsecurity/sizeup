"""CAD JSON API under /api/cad/ (served by sizeup/web/server.py). Every POST takes a JSON body;
a bad one is a 400 {"error": reason}.

Who: on the hub behind Cloudflare Access the server hands each request the verified identity
(sizeup/cloud/access.py), and every POST's `operator` is that person ("Name <email>", Settings >
Users), whatever the page sent: post() is the one place every write goes through. Without Access,
`operator` is what the page sent (the Operator field), as before.

Roles (user, 2026-10-08: "now that i added a colleague and myself, myself as an admin i should only be
the one to make changes?"; tiers added 2026-12-03): with that verified person, every POST is checked against WRITES
first (permit(); server.py asks the same for its own POSTs). Roles, most to least: platform_admin > app_admin >
dispatcher > viewer (sizeup/rbac.py); the legacy "admin" is platform_admin. A POST needs one of the levels read <
active < dispatch < app < platform: a platform admin has all, an app admin up to "app" (the department's Settings,
lists, units, radio names, users below platform), a dispatcher up to "dispatch" (runs calls), a viewer (and a
deactivated user) only looks; a 403 {"error"} otherwise, logged with the level and the role. "platform" is the hub
itself: push topics, tokens, AWS spend, retention, logs, stations and radio hardware, import. A route not in WRITES
is platform. Settings sections are classified by rbac.SECTION_TIER (mixed ones by action: section_need), the GETs
above read by rbac.READ_TIER; an app admin never creates, grants, edits or deactivates a platform admin (permit() and
Settings._users_op again). Until there is an active platform admin with a sign-in email anyone signed in may do
anything (Settings.standing()). Without Access nothing is checked: a typed or picked name is no proof of who is at
the console. whoami: may (the role that counts), tier (the highest level it reaches), admin (legacy: true for a
platform admin only).

Activity (user, 2026-10-08: "lets add some per user logging too"): with that verified person, each
write that goes through is a sentence in their activity (DOES, next to WRITES), each refusal too,
and their first request of each Access login a "signed in" (visit(); sizeup/cad/activity.py).
Without Access nothing is recorded there.

GET  /api/cad/state                       lists, units, events (open, recently closed), run cards
GET  /api/cad/stream                      SSE: the state, then each second only what changed (server.py Broadcaster)
GET  /api/cad/geocode?q=209 westchester   location suggestions, Port Chester / Rye Brook first, each with its town
                                          (with the place search's mile markers, exits and named places, #67)
                                          each with place, street_address, cross (the streets at each end of its block)
                                          and block (for the map), #204; two streets typed ("N Main St / Westchester
                                          Ave", "n main & west", #213): where they meet in our towns, at most 25 (total,
                                          more), cross = both streets; a street under two letters: error; an address
                                          with the department's names at it: each name first (place, at_address)
GET  /api/cad/geocode/here?lat=&lon=      the new call's map (#204): the address point, intersection and named place
                                          nearest a click (each a suggestion as above), the names at that address
                                          (at_address: [...]) and the street under it; read only
GET  /api/cad/places?q=287 eb mm 10&near=lat,lon&iid=&limit=
                                          place search (#67: a note's "@"): {places: [{kind (address | intersection |
                                          street | place | milemarker | exit), label, sub (town), lat, lon, source,
                                          category?, detail?, route?, dir?, value?, at?, score}]}, our towns first, then
                                          nearest to near (else the event iid's point); read only: viewers too
GET  /api/cad/places/map                  the maps' Common places layer: the department's located place names as
                                          GeoJSON, one point per spot (a site at its primary, all its addresses);
                                          ETag (304), the state's places_rev moves with them; read only: viewers too
GET  /api/cad/area/checks?person=<id>     only with `area` on: that person's phone's automatic duty checks (#1680), newest
                                          first; admins only (ADMIN_READS), in their activity
GET  /api/cad/responders[?call=<id>]      only on a hub with responder status on (else 404; whoami says "responders"):
                                          {duty: [{name, callsign, place, since, until}], area: [{name, callsign}],
                                          calls: {<id>: {counts, items: [{name, callsign, status, to, eta_at, at,
                                          station, rig}]}}} (area: in the area and not on duty; only with `area` on):
                                          the open calls (and `call`, a closed one) with an answer; signed in, active;
                                          ETag (304). With profiles on, each person also has company {id, name}, rank
                                          {id, short, name} and quals [the same], each only where there is one
GET  /api/cad/rigs/people                 only on a hub with location from the rig choice on (else 404; whoami says
                                          "rig_people"): {people: [...]}, who is on the way to a firehouse or at one, as
                                          GET /api/v1/rigs gives them (#1405, sizeup/follow.py); signed in, active; never
                                          stored (no-store) and never in the state
GET  /api/cad/runcards                    run cards
GET  /api/cad/airport                     the Airport map layer (#87): data/khpn_airport.geojson, with "airport" (where the
                                          field is) and "sources"; {} when the file isn't there
GET  /api/cad/incident/<id>               one event with its units, chronology and dispatches
GET  /api/cad/history                     the Incident database: every numbered event, newest first
GET  /api/cad/incident/<id>/here          History here (#403, sizeup/cad/history.py): {key, total, recent (the last 5 at
                                          the building), year {n, by_type}, false_alarms {n, calls}, notes (premise)}
GET  /api/cad/search?where=&from=&to=&type=&unit=&disposition=&text=&page=&size=
                                          the Search page (#403): numbered events newest first, {rows, total, page, size,
                                          pending}; from / to: a date or unix seconds; text: words (a prefix each) or a
                                          "phrase" in the remarks, comments and transcripts. Anyone signed in; page 0 is
                                          in the person's activity (kind "search": who, the filters, the count)
GET  /api/cad/search.csv?...              the same as a spreadsheet (at most 20000): admins only (ADMIN_READS); audited
GET  /api/cad/premise?where=&all=1        premise notes (#403, sizeup/cad/premise.py): {notes, categories, priorities}
POST /api/cad/premise                     {incident_id | where, text, category?, priority? (1-3), review_at?, expires_at?}
POST /api/cad/premise/<id>                {text?, category?, priority?, review_at?, expires_at?, action?: expire | restore}
POST /api/cad/premise/<id>/ack            {incident_id}: seen on that call. All three: dispatchers and admins, in the
                                          Settings audit log (section "premise")
GET  /api/cad/preplan?bbox=w,s,e,n | incident=<id> | where=<address> | (all=1)
                                          pre-plan points (#456, sizeup/cad/preplan.py): {points, gen}; a viewport (the
                                          map's Pre-plan layer, at most 0.05 deg a side), a call's, a building's; with none
                                          of those, every point: admins. ETag (304); restricted kinds per person
GET  /api/cad/preplan/where?lat=&lon=&incident_id= | where= | point=&link=
                                          the editor's: the building a point there belongs to (dispatchers and admins)
GET  /api/cad/buildings..., POST /api/cad/buildings/<op>: the department's own buildings (#1181): docs/buildings-api.md
GET  /api/cad/preplan.csv                 every active point: admins only (ADMIN_READS); in the person's activity
POST /api/cad/preplan                     {kind, lat, lon, label?, note?, level?, priority?, review_by?, incident_id |
                                          where?, link?: auto | building | call | point}
POST /api/cad/preplan/<id>                {kind?, label?, note?, level?, priority?, review_by?, lat?, lon?, link?,
                                          action?: delete | restore (admins)}. Both: dispatchers and admins, in the
                                          Settings audit log (section "preplan")
GET  /api/cad/hydrants/<key>             a hydrant's card (#799, sizeup/cad/hydrants.py): {hydrant, history, gen}; the
                                          history: the Settings audit log, section "hydrants". Anyone signed in
GET  /api/cad/hydrants/search?q=&limit=   hydrants by number, street, asset id, status, class, "untested", town (#840):
                                          {rows, total, filters}; anyone signed in (the Search view's Hydrants tab)
GET  /api/cad/hydrants?q=&status=&flag=&town=&offset=&limit=
                                          the Settings > Hydrants list: {rows, total, counts, towns}; admins (ADMIN_READS)
GET  /api/cad/hydrants.csv?...            the same as a spreadsheet, every overlay column: admins (ADMIN_READS)
POST /api/cad/hydrants                    {lat, lon, number?, fields...}: a hydrant the county lacks
POST /api/cad/hydrants/<key>              {fields..., lat?, lon? (a move), action?: remove | restore | reset_position}
POST /api/cad/hydrants/import             {action: preview | apply, csv}: by key; nothing applied with a row in error.
                                          All three: admins (WRITES), in the Settings audit log (section "hydrants")
POST /api/cad/incident/<id>/notif         {kind}: a Notification's sub-type by hand ("" : the rules' again; sizeup/cad/
                                          notif.py): dispatchers and admins
POST /api/cad/incident/<id>/still-offline {action: keep | close}: a notice with no end time, answered
                                          (sizeup/cad/notices.py): dispatchers and admins
POST /api/cad/incident/<id>/hydrants      {action: apply {items?: [{id, key?}]} | back {ids?} | link {key} | dismiss {id}}:
                                          the hydrants a notification names, marked out of service / linked / back in
                                          service (audited as hydrant edits): admins, as every hydrant edit
GET  /api/cad/streetview                  {provider: "google", key} with a key set ([streetview] google_key: a browser
                                          key restricted by referrer), else {provider: ""}; no-store, never logged
POST /api/cad/streetview/open             the page asks before it makes a panorama: {ok, used, limit, why?}. Counts one
                                          (anyone signed in); {ok: false, why: "limit" | "unavailable" | "off"} makes
                                          none. Fails closed
GET  /api/cad/preplan/docs?incident=<id> | where=<address> | all=1 (admins)
                                          a building's site documents (#459, sizeup/cad/preplan_docs.py): {docs, gen,
                                          configured}; anyone signed in and active; admin-only ones: admins only
GET  /api/cad/preplan/docs/<id>           {doc, footprint}: one, and its building's county footprint (the align tool)
GET  /api/cad/preplan/docs/<id>/file | /plan (?dl=1)
GET  /api/cad/preplan/docs/<id>/thumb     a picture, small (a JPEG), for the lists; who may see the document
GET  /api/cad/site?incident=<id> | where= a building's own record, the county's, its notices and, by where, its earlier
                                          calls (sizeup/cad/sitepage.py)
                                          the file, or a floor plan's picture, streamed by the hub from the store (no
                                          links to it): nosniff, Content-Disposition, no-store, a CSP; 503 when busy;
                                          in the person's activity ("Opened site doc 12")
POST /api/cad/preplan/docs                the file itself as the body (at most 25 MB: PDF, PNG, JPEG by content), with
                                          X-Sizeup-Doc: URI-encoded JSON {kind, title, floor?, page?, admin_only?,
                                          incident_id | where} (server.py reads it before the 64 KB JSON limit)
POST /api/cad/preplan/docs/<id>           {title?, kind?, floor?, page?, admin_only? (admins), corners? ([[lon, lat] x 4]
                                          | null), action?: delete}. Both: dispatchers and admins, in the Settings audit
                                          log (section "preplan_docs")
GET  /api/cad/admin                       record counts and the next event number
GET  /api/cad/whoami                      {email, name, callsign, source: "access" | "none", role, enforced}: who
                                          signed in; with Access also {active, may, bootstrap, admins: [names]}; with
                                          profiles on, titles {company?, rank?, quals?, primary_unit?} (#1438)
GET  /api/cad/activity?email=&kind=&since=&limit=
                                          per-person activity on the hub (sizeup/cad/activity.py), newest first:
                                          {rows, seen: [{email, name, last_seen, last_ip, last_ua}], all, email};
                                          an admin sees anyone's (email: one person, none: everyone), anyone
                                          else only their own (403 for someone else's)
GET  /api/cad/export/activity.csv?email=&kind=&since=   the same as a spreadsheet: admins only
GET  /api/cad/settings                    the Settings page: lists, units, dispatch, operators, system (sizeup/cad/settings.py)
GET  /api/cad/profile                     my profile (#1273, [mobile] features "profiles"; 404 else; signed in only):
                                          {primary_unit, company, rank, quals, app_role, app_role_name, companies: [{id, name, home}]}
POST /api/cad/profile                     {company: id | ""}: the signed-in person's own company, nothing else
GET  /api/cad/settings/export             every setting as one JSON file (edits, run cards, operators)
GET  /api/cad/settings/audit?section=     every Settings change (who, section, key, old -> new), newest first
POST /api/cad/settings/<section>          {action, ..., operator?}: event_types | event_subtypes | dispositions |
                                          received_via | unit_statuses | event_class | event_notice | type_subtypes | geo_town_order | units |
                                          places {action: set, name, aliases?, place: {label, lat, lon, sub?}, note?} |
                                          {action: delete, key}: the department's own place names (#67) |
                                          local_addresses {action: set, address ("189-1/2 Example St"), lat,
                                          lon, town?, note?, key? (the point edited)} | {action: delete, key}: the
                                          department's own address points (sizeup/geo/localaddr.py) |
                                          common_places {action: preview | apply, file (base64 .xlsx / .csv),
                                          filename?, columns?: {address, name, town}} | {action: remove}: the county's
                                          common place names (sizeup/cad/commonplaces.py; the body up to 4.5 MB) |
                                          dispatch | users | runcards | import (dry_run / apply) |
                                          dispatch {action: "voice_preview"} -> {text, audio_url, audio_note}:
                                          a sample said by the voice set now (the same render as a dispatch)
                                          channels {action: set | set_many | reset, key ("FG1", "tg:307") | keys,
                                          record?, transcribe?, engine?: local | aws | both, second?} (Settings > Radios) |
                                          stt {action: set | reset, key: vocabulary | aws_monthly_limit_usd, value}
                                          | {action: push}: the vocabulary to Amazon Transcribe (sizeup/channels.py)
                                          tones (the tone book, #80/#115/#122): {action: set, a_hz, b_hz, places, service,
                                          role?, confirmed?, ours?, page?, list?} a pair named or edited (page: read again) |
                                          {action: move, key, places, service} a pair under another entity (or a new one) |
                                          {action: entity, key, ours?, notes?, aliases?} | {action: merge, key, into:
                                          {places, service}} | {action: delete | reset, key} | {action: reread, page}: the
                                          page's recording through the tone decoder again
                                          camera_wall {action: set, key: margin_m, value} | {action: camera, id, mode: auto |
                                          include | exclude} | {action: reset}: the camera wall's area (#125, Settings > App > Console > General)
GET  /api/cad/tones                       {named: [pairs named here], choices: [{key, name, places, service, aliases,
                                          ours}] (the tone book's entities, the county's agencies), places (one canonical
                                          list), services, names, ours: the ours entities' names}
GET  /api/cad/stt                         Settings > Radios > Vocabulary: {vocabulary: {phrases, edited, suggestions,
                                          aws (as sent), skipped, sig, state}, limit, aws (where it runs, this month's cost)}
GET  /api/cad/squelch                     Settings > Radios > Squelch: {channels: [{key, set, default, running, hiss_db,
                                          quieting_db, floor_db, short_per_min}], sync, chatter_per_min, ranges}
POST /api/cad/settings/squelch            {action: set {key, open_db?, close_db?, min_open_s?: null = default} | reset {key}}:
                                          an FM channel's squelch, applied live on the station (sizeup/channels.py): admins;
                                          a paging channel's Open / Close only, guarded (settings.py _paging_guard)
POST /api/cad/settings/signal_metrics    {action: set {key, value} | reset {key}}: the suggested squelch's margin and the
                                          shift warnings' thresholds (sizeup/cloud/metricsinsight.py, #606): admins, audited
GET  /api/cad/export/<name>.csv           incidents | calls | unit-history | event-log, the sheet's columns
GET  /api/cad/dispatch/<id>.wav           a logged dispatch's audio
GET  /api/cad/audio/<key>.wav             a preview's audio
GET  /api/cad/tts/voices                  {engine, voice, speed, fallback_voice, voices: [{id, name, accent, gender,
                                          engines? (Polly's)}], polly_engine? (the one in use)}
POST /api/cad/incident                    Accept event: {type, subtype?, emergency?, received_via?, until_at?,
                                          address?, cross_street?, caller_name?, caller_address?, phone?,
                                          remarks?, lat?, lon?, geo_label?, operator?; an Airport event (#105):
                                          acft_type?, acft_nature?, acft_eta? (minutes), acft_runway? (16|34|11|29),
                                          acft_souls?, acft_level? (1-5, from the souls unless given), acft_fuel?, acft_cargo?}
POST /api/cad/incident/<id>               edit: any of the fields above, and map_layers?: {layer: true|false} | null, the
                                          map's layer set for this event (#111; "cameras", "gis:hydrants" ...; null: the default);
                                          never its status. quiet?: true: the record put right, its timeline line labelled
                                          "quiet edit"; a closed event only so (Quiet edit: it stays closed, "after close")
POST /api/cad/incident/<id>/accept        {type?, subtype?, operator?}  a 60 Control page -> pending (numbered)
POST /api/cad/incident/<id>/dismiss       {operator?, reason?}   a 60 Control page nobody takes
POST /api/cad/incident/<id>/close         {disposition, operator?}  units cleared
POST /api/cad/incident/<id>/reopen        {operator?}  a closed or dismissed event back on the boards, its number kept
                                          (#89): closed -> pending, no unit on it (a notice: shown open again;
                                          a unit put on it: active), the disposition cleared into the chronology;
                                          dismissed -> queued (60 Control, to accept or dismiss); no unit comes back
                                          by itself. 400 for an open event; dispatchers and admins
POST /api/cad/incident/<id>/note          {text, units?: ["E63"], places?: [{label, lat, lon, kind?, sub?, source?}],
                                          operator?}   units: the unit tags (who said it); places: its "@" places, each
                                          kept while "@label" is in the text (never moves the event)
GET  /api/cad/incident/<id>/units?q=e6    unit autocomplete: on the event first, then fire units, then the rest
POST /api/cad/incident/<id>/recommend     {type?, subtype?}      -> {units, unfilled, already, card, note}
POST /api/cad/incident/<id>/feed-use      {field: type|location} -> the event: the CAD feed's value over a person's (#297)
POST /api/cad/incident/<id>/merge         {into, nested?, operator?} (nested true: from the "Same call?" row, 400 when
                                          no longer shown there) a page's own queued card merged into the CAD feed's event it
                                          is (the card's "Merge into #N", sizeup/cad/pagematch.py): its page goes there,
                                          the card dismissed | {undo: true, operator?} that merge undone (the card queued
                                          again). Dispatchers and admins; 400 for a card with units on it
                                          An "Upgrade of #N?" card, or one whose call closed while it waited
                                          (merge_offer {upgrade, closed}), may go onto a closed one; a call a page
                                          was put on by itself lists it (upgraded_by [{card}]: undo takes it apart)
POST /api/cad/incident/<id>/separate      {operator?} a page shown inside a county call's card ("Same call?", incident
                                          nested_in {into, ref, address, why}, sizeup/cad/pagenest.py), or one taken back
                                          out of it (incident apart {into, ref}), queued or accepted, kept as its own
                                          call: its own card from then on, remembered; units, status and address are
                                          not touched. Said already: no change. 400 for a card never shown inside a
                                          call. Dispatchers and admins
POST /api/cad/incident/<id>/auto-undo     {step, operator?}  an automatic step (60 Control dispatching, #311; the event's
                                          auto.steps) taken back: the unit (or the close) is then a person's
POST /api/cad/incident/<id>/ma-return     {step, release, operator?}  "Mutual aid returned: release R40?" (auto.release_pending)
                                          taken (those units back in service) or dismissed, once
POST /api/cad/incident/<id>/radio-responding {step, responding, operator?}  "E61 talked with 60 Control: responding?"
                                          (auto.responding_asks, sizeup/cad/talking.py) answered, once
POST /api/cad/incident/<id>/keep          {traffic_id, undo?, operator?}  an automatic radio-log link (mention / fireground,
                                          #311) confirmed: its audio and row are kept like any on the event
POST /api/cad/incident/<id>/channel       {talkgroup, remove?, operator?}  the county talkgroup the event is worked on
                                          (sizeup/cad/opchannel.py): its traffic goes on it; remove: off for good
POST /api/cad/dispatch-mode               {mode: 60control | pcfd, operator?}  the header's switch (#311,
                                          sizeup/cad/automode.py); dispatchers and admins; in the Settings audit log
POST /api/cad/incident/<id>/preview       {unit_ids, full?, remarks?, audio?} -> {text, kind, audio_url, audio_note, remarks,
                                                                    tones, tone_warnings}
                                          the text at once (audio_url null); audio: true renders it too (seconds, #426)
POST /api/cad/incident/<id>/dispatch      {unit_ids, operator, channel?, full?, remarks?} -> {dispatch_id, text, audio, ...}
                                          remarks: said as "Reported: ..." (at most 500 characters)
                                          answers before the voice is rendered (#426): audio "pending", audio_url null;
                                          the state's dispatch row (incidents[].dispatches[]: audio pending | ready |
                                          failed, has_audio, audio_note) brings it: GET /api/cad/dispatch/<id>.wav
POST /api/cad/incident/<id>/upgrade       {type?, subtype?, info?, remarks?, unit_ids?, full?, operator, channel?, preview?}
                                          like dispatch; preview: true is the text only (audio: true renders it too)
POST /api/cad/incident/<id>/attach        {unit_ids, operator?}  units on a notice, no dispatch;
                                          another agency's unit (any event): on it Dispatched (its set's first
                                          status), then its statuses (#219); status DP (DO: a third party's) puts
                                          it on as that. A third-party unit (keyholder, utility, police) whatever
                                          the status asked: Dispatched or Dispatch other, never Responding
                                          -> {ok, moved, as: {unit: status it went on as}, status?}
                                          {unit_ids, status: RS | OL | ET | IC, operator} -> {ok, moved, status}: on
                                          any open event in that status, not dispatched (no Disp time, no dispatch
                                          logged, nothing said); 400 for a unit already on it, out of service, or
                                          another agency's in a status not in its set; one on another call is moved
POST /api/cad/unit/<id>/status            {status, operator?, note?}  IC (incident command): one unit per event,
                                          whoever held it there goes back to OL (command_from: [names])
POST /api/cad/unit/<id>/station           {station, operator?}  home firehouse (data/firehouses.json name; '' unsets)
POST /api/cad/runcards                    {type (TYPE or TYPE/SUBTYPE), slots, spoken?, remarks?, rename_from?}   add / edit one
POST /api/cad/runcards/delete             {type}
GET  /api/cad/radios                      the radio registry (radio ID -> rig), conflicts, units not fitting
                                          the ID pattern, the edit log
POST /api/cad/radios                      {system: mdc|fleetsync|p25|mrrs, radio_id, unit?, label?, source?, notes?, operator?,
                                          fix_past? (default false)} add / edit (mrrs: a label, never a unit); a unit
                                          changed or cleared with fix_past true moves the radio's rows of the last 30 days
                                          off the old unit (Comms.rerig, #977): the answer's "past" says how many
POST /api/cad/radios/delete               {system, radio_id, operator?}
POST /api/cad/radios/range                {system: mrrs, lo, hi, label, notes?, id? (edit), operator?}  another system's
                                          ID block -> a label (never overlapping another; an ID's own label wins)
POST /api/cad/radios/range/delete         {id, operator?}
POST /api/cad/outside-units              {id, name?, department?, operator?}  the name and department shown for another
                                          department's unit on our calls (mutual aid, sizeup/cad/outside.py; '' = as
                                          worked out); {assignment, remove: true, operator?}: a wrong one taken off
                                          its call for good; admins
POST /api/cad/radio-id                    {system: mdc | fleetsync, radio_id, unit? | label? | ignore?, operator?}  who a
                                          new FG1 radio is (#163, the state's radio_ids; sizeup/cad/newids.py): unit
                                          names it (its transmissions go on that unit's events), label just says who,
                                          ignore stops asking; dispatchers and admins, only for an ID nobody has set
GET  /api/cad/comms?unit=&channel=&event=&pcfd=1&emergency=1&since=&until=&main_limit=&limit=&rev=
                                          every transmission (newest first) with its rig, radio ID, events, the
                                          emergency button and its alarm (emergency=1: only those, #128); Main
                                          and Other each their own newest main_limit (200) / limit (300), #241
                                          The Radio page's views (#415): any of ?view=ours|police|ems|transit|air|all
                                          ?system= ?group= ?source= ?service= ?tier= ?dept= ?safety=1 ?mute= ?before=
                                          ?changed= ?at= ?linked=1 ?unit=a,b gives one page {rows, older, newer, next, cursor, reload}
                                          (Cad.comms_query). Another system's rows: only to a viewer who may see them
GET  /api/cad/radio-names              {rev, names, shorts, systems, freqs}: what every channel / talkgroup label on
                                          the page shows (sizeup/radionames.py, static/radio-names.js); another
                                          system's keys only to a reader who may see its traffic
GET  /api/cad/comms/sources?rev=          the Radio page's tree: {live, sources: [{key, system, group, name, service,
                                          tier, ours, last, counts: [[minutes ago, calls]], emergency}], folders: the
                                          admins' folders (#607) | null, views: the rail's views} (Cad.comms_sources)
POST /api/cad/incident/<id>/link          {traffic_id, operator}  put a transmission on the event (why manual)
POST /api/cad/incident/<id>/unlink        {traffic_id, operator}  take it off: an auto link (unit, channel,
                                          dispatcher) stays off (sizeup/cad/comms.py radio_link_exclusions)
GET  /api/cad/rigs                        board units (PCFD's own flagged), for the talk alerts
POST /api/cad/prealert/<id>/dismiss       {operator?, reason?}  a phone pre-alert from Tapout that is nothing
                                          (sizeup/prealert.py; the state's "prealert"); dispatchers and admins
GET  /api/cad/export/prealerts.csv        every ring kept (90 days) with its outcome: matched / dismissed / expired
POST /api/cad/airport-alert/<id>/accept   {operator?}  an airport pre-alert (HPN ATC, #233; the state's airport_alerts;
                                          sizeup/cad/airport_alerts.py) made into a PENDING event: never a dispatch
POST /api/cad/airport-alert/<id>/dismiss  {operator?, reason?}  ... that is nothing; dispatchers and admins
POST /api/cad/airport-alert/<id>/aircraft {hex, reject?, operator?}  which aircraft a 60 Control alert is about (#1463,
                                          sizeup/alert_aircraft.py): one of its candidates or one on ADS-B now;
                                          reject: not this one, never taken again
GET  /api/cad/export/airport-alerts.csv   every airport pre-alert kept (90 days), ATC and ADS-B, with its outcome
POST /api/cad/hint/<id>/accept            {operator?, confirm?}  a unit status suggested from the radio (#37, the state's
                                          status_hints; sizeup/cad/statushints.py): set, with "Status from radio
                                          (heard 14:32:10 “...”)" in the chronology; dispatchers and admins; a unit out of
                                          service (oos: true): 400 unless confirm: true (sizeup/cad/oos.py)
POST /api/cad/hint/<id>/dismiss           {operator?}  not so: that transmission never suggests it again
POST /api/cad/notice/<id>/acknowledge     a notice (#1349) seen by the signed-in person, for themselves only (no body is
                                          read): as the app's (sizeup/responders.py acknowledge). Signed in, not
                                          deactivated; 404 where responder status is off. Who has: the state's notice_acks.
POST /api/cad/oos-notice/<id>/service   {operator?}  an automation refused on an out-of-service unit (the state's
                                          oos_notices; sizeup/cad/oos.py): the unit back in service (its free status);
                                          /dismiss: left out of service. Dispatchers and admins; 400 once it lapsed
                                          (5 min, or its call closed)
GET  /api/cad/export/status-hints.csv     every suggestion and how it ended (accepted / dismissed / expired ...)
GET  /api/cad/alarms                      the emergency alarms (sizeup/cad/alarms.py, #128): {open, more, notices, notices_more,
                                          recent, drill, all: {open, notices} (every unacknowledged one), settings: {keywords, channels, other, drill, defaults, edited, push}, history}
POST /api/cad/alarm/<id>/ack              {operator?}  an emergency alarm (or notice) seen: who and when, in the linked
                                          event's chronology too; dispatchers and admins (viewers see it, can't)
POST /api/cad/possible-mayday/<id>/dismiss   a "possible mayday, not confirmed" line put away (state alarms.possible)
POST /api/cad/alarm/<id>/clear            {operator?}  all clear (resolved, not just seen): its button's window ends
                                          (the talkgroup and radio no longer kept with Record off); acknowledges it
                                          too; in the chronology; dispatchers and admins
POST /api/cad/reminders/ack               {key, operator}: a reminder (sizeup/cad/reminders.py) OK for everyone for the
                                          snooze minutes; in the event's chronology. Dispatchers and admins
POST /api/cad/settings/alarms             {action: set | reset, key: keywords | channels | other | drill | shared_mayday_ours_only, value}: admins
GET  /api/cad/datasources[?rev=]          Settings > Data sources (#186, sizeup/datasources.py): every data pull with
                                          {key, name, group, source, last_fetched, next_due, ok, error, items, bytes,
                                          schedule (managed | builtin | none), every, running, ...}, rev; ?rev= the same:
                                          {rev, same: true}. Admins and dispatchers (a viewer: 403). Polled by the panel
                                          while it is open: never in the state push
POST /api/cad/cameras/<id>/dvr/pin        {on: bool}  keep recording a camera (#277, sizeup/dvr.py; dispatchers, admins)
POST /api/cad/cameras/<id>/dvr/clip       {from, to (unix s), incident_id, note?}  save a recorded range (at most 60 min,
                                          within what the DVR has) as a camera clip attached to the event (#323,
                                          sizeup/attachments.py): {ok, attachment} at once ("saving"), uploaded in the
                                          background; dispatchers and admins; audited. No bucket: 400 "not configured"
GET  /api/cad/incident/<id>/attachments   {configured, attachments: [{id, kind (camera | radio), source, source_name,
                                          start, end, bytes, note, status, created_by, created_at, objects: [{name,
                                          bytes, sha256}], play?, download?}]} in time order (also in GET
                                          /api/cad/incident/<id> as "attachments"); ?deleted=1: the deleted ones too
GET  /api/cad/incident/<id>/attachments/audit   every attach / view / download / export / delete of its attachments
GET  /api/cad/incident/<id>/export.zip    every attachment's objects, with manifest.json (sizes, sha256, verified); audited
GET  /api/cad/attachments/<id>            one attachment; .../index.m3u8 (a camera clip as a VOD playlist, a view: audited),
                                          .../<n>.ts (its segments, from S3), .../audio.wav (a radio one; audited),
                                          .../download (one .ts or .wav; audited). Anyone signed in; never public
POST /api/cad/attachments/<id>/delete     {}  admins only: the objects deleted, the row and its audit kept
POST /api/cad/incident/<id>/audio/delete  {}  platform admins: the incident's radio audio (saved copies and live
                                          recordings) for good, audited; transcripts and camera clips stay
POST /api/cad/datasources/<key>/refresh   {operator?}  Refresh now: runs in the background, the answer at once
                                          ({ok, source: the row, running}); 429 {error} when refused (refreshing already,
                                          too soon after the last, or the source is resting); admins; in the person's
                                          activity and the Settings audit log
GET  /api/cad/logs?source=station|hub|all&unit=&level=&q=&start=&end=&limit=
                                          Logs Insights over the station's logs and the hub's (sizeup/cloud/cwlogs.py),
                                          newest first, bounded (7 days, 500 rows); /status: set up or not, today's
                                          volume, the station's shipper. The hub's only; a signed-in admin only
GET  /api/cad/stations                    Settings > Station > Stations (sizeup/cloud/stations.py): each station (id, name,
                                          created, rotated, revoked, last used, its live row: online, build / behind,
                                          health, token it came on, #1069) and which is the hub's; never a hash.
                                          The hub's only; a signed-in admin only
POST /api/cad/stations                    {action: add {id, name?} | rename {id, name} | rotate {id} | revoke {id} |
                                          delete {id} (a revoked one) | listen {id} | stop {id} (a second station let
                                          in to listen, #1071) | carry {unit, station: id | "auto" | "" (the hub's),
                                          failover?} (a channel given to a station)}: a signed-in admin only. add / rotate answer
                                          {token, status_token} (no-store), the one time they are shown. In the
                                          Settings audit (System) and the person's activity: the action and id, no token
GET  /api/cad/tapout                      Settings > Platform > Stations > Tapout (sizeup/cloud/tapout.py): the ring
                                          detector's keys (never a hash) and its state. The hub's only; a signed-in admin
POST /api/cad/tapout                      {action: add {id, name?} | rename {id, name} | rotate {id} | revoke {id} |
                                          delete {id}}: a signed-in admin only. add / rotate answer {token}
GET  /api/cad/stt-workers                 Settings > Station > STT workers (sizeup/cloud/sttworkers.py, #639): each GPU worker
                                          (id, name, created, rotated, revoked, last used, its live state, its
                                          settings from the hub: config {rev, values} and config_view) and the pool's
                                          switches, config_keys (the settings' rules); never a hash. The hub's
                                          only; a signed-in admin only
POST /api/cad/stt-workers                 {action: add {id, name?} | rename {id, name} | rotate {id} | revoke {id} |
                                          llm {id, on} | update {id, mode: auto|hold|pin, commit?, sha256?} (its
                                          self-update) | config {id, set: {key: value | null}} (its settings from
                                          the hub, #968: sizeup/cloud/workerconfig.py; a line per key in the audit;
                                          answers warnings: keep_awake / managed_models off)
                                          | pool {on?, classes?} | channel_model {key, model?, context?
                                          (on|off|default), callsigns?} (a channel's speech model, sizeup/sttmodels.py;
                                          audited as Radios; a model change goes through HubApp.stt_champion_change
                                          first: intel told; challenger?, pct?: its challenger, #869) | promote {key,
                                          confirm?} (its challenger becomes its champion, only on evidence:
                                          sttscore.promote_ok; without confirm: {confirm: the evidence}; intel told
                                          first; audited as Radios) | llm_model {model?, priority?} (the workers' local LLM:
                                          an llm_models id or "" for the default, and yield|keep; audited as System)}:
                                          a signed-in admin only. add / rotate answer {token}
                                          (no-store), the one time it is shown. In the Settings audit (System) and the
                                          person's activity: the action and id, no token
GET  /api/cad/devices                     Settings > Users: devices (the app's sign-in, #558): name,
                                          platform, app version, last seen; an app admin sees everyone's, anyone their
                                          own. Only where the sign-in is on (404 else); never a token
POST /api/cad/devices                     {action: revoke, id}: an app admin any device (a platform admin's: a
                                          platform admin), anyone their own; in the person's
                                          activity (kind "revoked") by the sign-in itself
GET  /api/cad/metrics?subject=&station=&from=&to=&res=raw|hour|auto&kind=&metric=
                                          the station's signal metrics (sizeup/cloud/metricstore.py): a channel's ("FG1")
                                          or a P25 system's ("p25", "p25:<system>") floor / tx / cc series, raw (a week at
                                          most) or hourly (n, lo, p50, p90, hi), with the events that explain a shift (the
                                          station's and the Settings audit's); no subject: what series there are. The
                                          hub's only; a signed-in admin only (never without a verified sign-in).
                                          metric= one or several, comma-separated. ?view=squelch: each channel's
                                          suggested squelch and the numbers behind it; view=spark: 24 h in half hours
                                          (Health); view=shifts: the shift warnings (sizeup/cloud/metricsinsight.py)
GET  /api/cad/notify                      Settings > Platform > Alerts > Pushes (sizeup/notify.py Pushes): each kind's
                                          topic in effect and where it came from (Settings / SSM / config / off), the
                                          last push and test; admins only (the names are secret; ADMIN_READS)
GET  /api/cad/health                      the hub only, served by server.py: Settings > Station > Health (sizeup/cloud/health.py);
                                          admins only (ADMIN_READS, #203: nobody else sees station health)
GET  /api/cad/health/copies               the hub only, served by server.py: what each station hears of each channel, while
                                          a second one listens (sizeup/cloud/compare.py report()); admins only
GET  /api/cad/health/carriers             the hub only, served by server.py: the station each channel is taken from, since when and
                                          why, the last moves (sizeup/cloud/failover.py report()); admins only
GET  /api/cad/perf                        the hub only, served by server.py: where the hub's CPU goes, by thread
                                          (sizeup/perf.py, #425), on Settings > Station > Health; admins only (ADMIN_READS).
                                          POST /api/cad/perf/profile {seconds}: a sampled profile (admins; WRITES)
POST /api/cad/settings/notify             {action: set {key: alerts | status, topic ("" = the default)} | off {key} |
                                          reset {key} | server {value} | test {key}}: admins; audited without the names
POST /api/cad/settings/datasources        {action: set, key, value: off | hourly | daily | weekly | monthly} | {action:
                                          reset, key?}: how often a data source is refreshed; admins
POST /api/cad/settings/atc                {action: set {key: identify | map | vocab, value: true | false} | reset {key}}: who is
                                          talking on HPN Tower (#252, sizeup/atc_talkers.py) on the rows / the map; platform admins
POST /api/cad/settings/hydrant_display    {action: set {key: assume_c, value: true | false} | reset {key}}: untested hydrants
                                          drawn as an assumed Class C, marked "C*" (#840, sizeup/cad/hydrants.py); admins
POST /api/cad/settings/rig_location       {action: set {key: on, value: true | false} | reset {key: on}}: rig location
                                          (off by default) | {action: tie {id, unit} | untie {id} | clear_phone {id}}: whose rig a person's
                                          signed-in device is (#1285, sizeup/cad/rigs.py)
POST /api/cad/settings/driver_lists       {action: add | remove, id, unit}: the rigs a person drives (#1393,
                                          sizeup/cad/driverlists.py; [mobile] features "driver_lists", else no such
                                          section). Admins; only they are sent the lists, by GET settings and the audit log
POST /api/cad/settings/dongle_swap        {action: set {key: auto_critical, value: true | false} | reset {key}}: a gone
                                          dongle's Fire/EMS 15 or paging job moved by itself to the one new dongle that
                                          fits (sizeup/cloud/dongleswap.py; off by default); admins
POST /api/cad/settings/hub_errors         {action: set {key: on | per_signature | total, value} | reset {key}}: the hub's own
                                          error spikes to the status topic (#285, sizeup/errwatch.py); admins
POST /api/cad/settings/department_units  {action: set {key: a feed's department entry code, value: the department,
                                          accepts?: true} | reset {key}}: a whole department paged, never a unit
                                          (#370; accepts: it accepts a call alone in 60 Control mode); admins
POST /api/cad/settings/feed_types        {action: set {feed, code: MAIN | MAIN,SUB, type, subtype?} | reset {key:
                                          "<feed>|<code>"}}: a feed's own type code mapped to ours, over the automatic
                                          mapping (sizeup/cad/feedtypes.py; Settings > Lists > Feed types); admins
POST /api/cad/settings/map_display        {action: set {key: detail_zoom | active_zoom | board_detail_zoom |
                                          board_active_zoom, value: a zoom} | reset {key}}: below it a rig is drawn small on
                                          the maps (#376, sizeup/cad/mapview.py); admins
POST /api/cad/settings/radio_folders      {action: set {folders: [{id, name, section, items}], base?} | name {key, name,
                                          base?} | reset {base?}}: the Radio page rail's folders for everyone (#607,
                                          sizeup/cad/radiofolders.py; name: one channel's display name, blank its own,
                                          also from Settings > Radios > Channels); admins
POST /api/cad/settings/radio_views        {action: set {views: [{id, name, mark, color, filter}], base?} | reset {base?}}:
                                          the Radio rail's views for everyone (sizeup/cad/radioviews.py); admins
POST /api/cad/settings/radio_services     {action: set {key, service} | set_many {services: {key: service}}}: a source's
                                          service (fire | police | ems | transit | air | other; automatic: none chosen)
                                          over its talkgroups file's and its words (sizeup/sourcekeys.py); its rows of
                                          the last 30 days re-tagged, off the request; from Settings > Radios > Channels
                                          and the rail's Edit; admins
POST /api/cad/settings/audio_retention    {action: set {key: _default | a channel's name | tg:<n>, value: days} | reset
                                          {key}}: how long the hub keeps that channel's clips, the ones already kept too
                                          (#414, sizeup/audiostore.py); _format: wav only for now; admins
POST /api/cad/settings/transcript_retention  {action: set {key: _default | a channel's name | tg:<n>, value: days} |
                                          reset {key}}: how long the radio log keeps that channel's transcripts and
                                          metadata (never shorter than its audio; sizeup/cad/comms.py prune); admins
GET  /api/cad/stt/corrections           hand-corrected transcripts: counts (n, reference, per domain; keep: corrected
                                          clips are keepers, kept: how many are); admins (ADMIN_READS)
GET  /api/cad/stt/corrections.jsonl     ?since=&until=&channel=&reference=1: the corrected clips as #428's JSONL (sizeup/cad/
                                          sttfix.py; + system, service, correction.based_on); admins only (ADMIN_READS);
                                          in the person's activity (kind "search"). Over 50,000 clips: X-Sizeup-Truncated,
                                          X-Sizeup-Next-Since and a last line {truncated, limit, next_since} (?since= that)
GET  /api/cad/stt/correction/<id>       a transmission's transcripts, what the editor starts from (prefill: {text, engine})
                                          and its correction (null: none); admins
POST /api/cad/stt/correction/<id>       {corrected, domain?, tags?: [{kind, start, end, value?}], reference?, based_on?} |
                                          {delete: true}: admins; in the Settings audit log (section stt_corrections: the
                                          admin, counts, no words; another system's: redacted for a reader with no sign-in)
POST /api/cad/settings/stt_corrections  {action: set, key: keep, value: true | false} | {action: reset, key: keep}: a
                                          corrected clip is a keeper (its transcript never pruned, its audio a record): admins
GET  /api/cad/intel                       Settings > Platform > Alerts > Intel (sizeup/intel/admin.py): the packs, categories and rules
                                          with their modes, weights and 7-day hits, the policy (kill switch, caps)
GET  /api/cad/intel/events?since=&bbox=w,s,e,n&mode=map,push&status=open|all&limit=
                                          radio pre-alert events (the map layer's): {events: [{id, pack, category, label,
                                          what, level, where, precision, confirmed, lat, lon, radius_m, place, town, alts,
                                          mode, status, first_at, last_at, until, traffic_ids ...}], now}. Both: anyone
                                          signed in (sourcekeys.may_see_context), 403 otherwise
GET  /api/cad/intel/squawk-trail?id=   a squawk event's aircraft: its whole trail in the radius {trails: [{hex, cs, on, pts}]}
GET  /api/cad/intel/aircraft-trail?id= an airport event's aircraft (sizeup/intel/airtrail.py): {hex, state (live | landed |
                                          left | ended | lost), trails: [{hex, cs, on, pts}], fix (where it was at the
                                          event's time), live (the map's aircraft while live), sos}; signed in
                                          (id < 0: an airport alert's row, -its pre-alert id, the same gate; and
                                          "note": sizeup/alert_aircraft.py air_trail)
POST /api/cad/intel/<id>/aircraft      {hex}: one of a not-identified airport event's candidates is its aircraft
                                          (engine.pick_aircraft; a labelled example in intel_feedback); as a note: anyone
                                          signed in and active; in their activity
GET  /api/cad/intel/list?from=&to=&level=&category=&source=&system=&decided=&held=&status=&page=&size=
                                          the Intel page (sizeup/intel/eventlog.py): every event at every level and
                                          status, newest first, 50 a page, and why each didn't push; anyone signed in.
                                          ?map=1: the page's map, every placed event of the filters (at most 2,000)
                                          as {pins: [{id, lat, lon, precision, level, category, held ...}], placed,
                                          unplaced}
                                          Airport pre-alerts are rows of it too (negative ids; upto_air pages them)
GET  /api/cad/intel/search?where=&text=&from=&to=
                                          Search's opt-in Intel events (#937): the time, area and words over the events
                                          kept (the range's newest 5,000 read off the store's lock, the area and words
                                          applied to them, 100 returned), each with where the words were; never the
                                          words heard; anyone signed in
GET  /api/cad/intel/<id>/notes            its notes (sizeup/intel/notes.py), oldest first; the audit for an admin;
                                          anyone signed in
POST /api/cad/intel/<id>/notes            {text?, tags?: [...], corrected_category?, corrected_place?, corrected_level?,
                                          corrected_pick?: {lat, lon, label, kind, place_key?} | null (the location
                                          box's suggestion), corrected_qualifier?, heard?}: a note, anyone signed in (its
                                          author: who signed in)
POST /api/cad/intel/notes/<nid>           the same fields | {delete: true}: its author or an admin; audited
POST /api/cad/intel/notes/<nid>/done      {done: "PR #123" | ""}: acted on (the review queue); admins
POST /api/cad/intel/notes/<nid>/alias     {remove?}: its heard words another name of the common place it picked (Settings
                                          > Lists > Place names: the place search and the radio read them), or taken off
                                          again; admins; audited. 409: another place's name or alias already
GET  /api/cad/intel/export.csv|.jsonl     ?from=&to= and the Intel page's filters: each event with its notes, tags,
                                          scores, rule hits, the model's record, verdicts and transcripts; admins
                                          (ADMIN_READS), in their activity (kind "search")
GET  /api/cad/incident/<id>/intel         the intel events linked to the incident (near_incident, incident_id) and
                                          their notes; anyone signed in
POST /api/cad/intel/<id>/dismiss          {verdict?}  a pre-alert that is nothing (dispatchers and admins)
GET  /api/cad/prealerts/<kind>/<id>       a pre-alert's More info (kind airport | intel | phone | radio; /cad#prealert/<kind>/<id>): its
                                          context bundle (sizeup/context_bundle.py: why, the transmissions and their
                                          audio, before / after, the place, site history, now, the outcome). Anyone
                                          signed in (403 otherwise, as the radio pre-alerts), every level (the Intel
                                          page's rows open it); 404 when there is none
POST /api/cad/intel/<id>/feedback         {verdict: useful | noise | wrong_place | wrong_type | late | missed | should_push,
                                          category?}
                                          anyone signed in
POST /api/cad/settings/intel              {action: set | pack | category | rule | local | reset, ...}: Settings > Platform >
                                          Alerts > Intel; platform admins; audited
POST /api/cad/settings/alert_mutes        {action: mute {key: a health alert kind, hours?} | unmute {key}}: shown on
                                          Settings > Station > Health, not pushed (#340, sizeup/cloud/health.py); admins
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from urllib.parse import parse_qs, unquote

from sizeup.logerr import kind as errkind
from sizeup import sourcekeys
from sizeup.cad import airport, driverlists, profiles, sitepage
from sizeup.cad import hydrants as hydrants_mod
from sizeup.cad.ownbuildings import Assign as BuildingAssign, Conflict as BuildingConflict, Hides as BuildingHides
from sizeup.cad.activity import CSV_MAX_ROWS, KINDS, MAX_ROWS
from sizeup.cad.preplan import Conflict as NoteConflict
from sizeup.cad.service import Cad
from sizeup import rbac
from sizeup.cad.settings import AliasNeedsConfirm, LastAdmin, PlaceNameTaken, TierRefused
from sizeup.cad.store import TZ, CadError
from sizeup.datasources import TooSoon
from sizeup.intel.notes import Forbidden as NoteForbidden


JSON = "application/json"
MAX_BODY = 65536
INCIDENT = re.compile(r"/api/cad/incident/(\d{1,9})(?:/(accept|dismiss|close|reopen|note|recommend|preview|dispatch|upgrade|attach|link|unlink|keep|return|feed-use|auto-undo|ma-return|radio-responding|merge|separate))?")
INCIDENT_CHANNEL = re.compile(r"/api/cad/incident/(\d{1,9})/channel")          # its operating channel (opchannel.py)
SUGGEST = re.compile(r"/api/cad/incident/(\d{1,9})/units")
HERE = re.compile(r"/api/cad/incident/(\d{1,9})/here")                          # History here (#403)
PREMISE = re.compile(r"/api/cad/premise(?:/(\d{1,9})(?:/(ack))?)?")              # premise notes (#403)
PREPLAN = re.compile(r"/api/cad/preplan(?:/(\d{1,9}))?")                         # pre-plan points (#456)
BUILDINGS = re.compile(r"/api/cad/buildings/(add|edit|retire|restore|merge|split|decide|undo|preview)")   # #1181
BUILDING = re.compile(r"/api/cad/buildings(?:/(\d{1,9}|at|history))?")
DOCS = re.compile(r"/api/cad/preplan/docs(?:/(\d{1,9}))?")                       # site documents (#459)
DOC_FILE = re.compile(r"/api/cad/preplan/docs/(\d{1,9})/(file|plan)")
DOC_THUMB = re.compile(r"/api/cad/preplan/docs/(\d{1,9})/thumb")
NOTIF_KIND = re.compile(r"/api/cad/incident/(\d{1,9})/notif")                   # a notification's sub-type (notif.py)
STILL_OFF = re.compile(r"/api/cad/incident/(\d{1,9})/still-offline")            # a notice with no end (notices.py)
NOTIF_HYD = re.compile(r"/api/cad/incident/(\d{1,9})/hydrants")               # ... its hydrants out of service
HYDRANT = re.compile(r"/api/cad/hydrants(?:/([ch][1-9]\d{0,9}(?:-[1-9]\d{0,3})?|import|search))?")   # hydrants (#799, #840)
EXPORT = re.compile(r"/api/cad/export/([a-z-]{1,20}\.csv)")
UNIT = re.compile(r"/api/cad/unit/(\d{1,9})/status")
UNIT_STATION = re.compile(r"/api/cad/unit/(\d{1,9})/station")
DISPATCH_WAV = re.compile(r"/api/cad/dispatch/(\d{1,9})\.wav")
PREVIEW_WAV = re.compile(r"/api/cad/audio/([0-9a-f]{20})\.wav")
SETTINGS = re.compile(r"/api/cad/settings/([a-z_]{1,30})")
PREALERT = re.compile(r"/api/cad/prealert/(\d{1,9})/dismiss")
AIRPORT_ALERT = re.compile(r"/api/cad/airport-alert/(\d{1,9})/(accept|dismiss)")
AIRPORT_AIRCRAFT = re.compile(r"/api/cad/airport-alert/(\d{1,9})/aircraft")          # which aircraft it is (#1463)
HINT = re.compile(r"/api/cad/hint/(\d{1,9})/(accept|dismiss)")
OOS_NOTICE = re.compile(r"/api/cad/oos-notice/(\d{1,9})/(service|dismiss)")      # automation refused (sizeup/cad/oos.py)
INTEL_EVENT = re.compile(r"/api/cad/intel/(\d{1,9})/(dismiss|feedback)")        # radio pre-alerts (sizeup/intel)
INTEL_AIRCRAFT = re.compile(r"/api/cad/intel/(\d{1,9})/aircraft")              # an airport event's aircraft, picked
PREALERT_INFO = re.compile(r"/api/cad/prealerts/(airport|intel|phone|radio)/(\d{1,9})")      # a pre-alert's More info page
INTEL_NOTES = re.compile(r"/api/cad/intel/(\d{1,9})/notes")                     # an intel event's notes (notes.py)
INTEL_NOTE = re.compile(r"/api/cad/intel/notes/(\d{1,9})(/done|/alias)?")        # ... one note: edit, delete, done, alias
INTEL_EXPORT = re.compile(r"/api/cad/intel/export\.(csv|jsonl)")
INCIDENT_INTEL = re.compile(r"/api/cad/incident/(\d{1,9})/intel")                # its linked intel events' notes
ALARM_ACK = re.compile(r"/api/cad/alarm/(\d{1,9})/ack")
NOTICE_ACK = re.compile(r"/api/cad/notice/(\d{1,9})/acknowledge")        # a notice seen: one's own (#1349)
ALARM_CLEAR = re.compile(r"/api/cad/alarm/(\d{1,9})/clear")
POSSIBLE_DISMISS = re.compile(r"/api/cad/possible-mayday/(\d{1,9})/dismiss")   # its line put away (#1664)
REMINDER_ACK = re.compile(r"/api/cad/reminders/ack")                             # a reminder OK'd (reminders.py)
DISPATCH_MODE = re.compile(r"/api/cad/dispatch-mode")
DATASOURCE = re.compile(r"/api/cad/datasources/([A-Za-z0-9_.:%-]{1,200})/refresh")
DVR_PIN = re.compile(r"/api/cad/cameras/([A-Za-z0-9_.:-]{1,64})/dvr/pin")      # keep recording a camera (#277)
DVR_CLIP = re.compile(r"/api/cad/cameras/([A-Za-z0-9_.:-]{1,64})/dvr/clip")    # a camera clip on an event (#323)
ATTACHMENT = re.compile(r"/api/cad/attachments/([0-9a-f]{16})(?:/(index\.m3u8|(\d{1,6})\.ts|audio\.wav|download|delete))?")
STT_CORRECTION = re.compile(r"/api/cad/stt/correction/([A-Za-z0-9_.:-]{1,120})")     # a hand-corrected transcript
INCIDENT_AUDIO_DELETE = re.compile(r"/api/cad/incident/(\d{1,9})/audio/delete")
INCIDENT_ATTACHMENTS = re.compile(r"/api/cad/incident/(\d{1,9})/(attachments|attachments/audit|export\.zip)")
DS_READERS = ("platform_admin", "app_admin", "dispatcher")      # who may see Settings > Data sources (#186)
# The GETs only an admin may read (with a verified sign-in, like WRITES): path -> why, in the 403. The rest of the
# GETs are anyone signed in's (Data sources: DS_READERS). server.py asks the same for the ones it serves itself.
ADMIN_READS = {
    "/api/cad/notify": "the push topics' names are secret",                  # Settings > Platform > Alerts > Pushes
    "/api/cad/health": "station health is for admins (Settings > Platform > Health)",   # #203: off the header, on an admin tab
    "/api/cad/health/copies": "which station hears a channel better is for admins (Settings > Platform > Stations)",   # server.py
    "/api/cad/health/carriers": "which station a channel is taken from is for admins (Settings > Platform > Stations)",   # server.py
    "/api/reception": "reception tests are the admins' (Settings > Platform > Stations > Receivers)",          # #410 (server.py serves both)
    "/api/reception/sample": "a reception test's audio is for the admin running it",
    "/api/cad/perf": "the hub's CPU and memory are for admins (Settings > Platform > Health)",          # #425 (sizeup/perf.py)
    "/api/cad/perf/profile": "the hub's CPU profile is for admins (Settings > Platform > Health)",
    "/api/cad/perf/mem": "what grows in the hub's memory is for admins (sizeup/memdiag.py)",
    "/api/cad/search.csv": "the search export is for admins",                # #403: many calls at once, off the hub
    "/api/cad/preplan.csv": "the pre-plan export is for admins",              # #456: every Knox box at once
    "/api/cad/hydrants": "the hydrant list is for admins (Settings > Hydrants)",          # #799 (a card: anyone)
    "/api/cad/hydrants.csv": "the hydrant export is for admins",
    "/api/cad/stt/corrections": "transcript corrections are for admins",      # the STT reference set (sttfix.py)
    "/api/cad/stt/corrections.jsonl": "the transcript corrections export is for admins",   # #428's JSONL
    "/api/cad/adapter-password": "the station adapter's password is for admins (Settings > Platform > Stations > Adapter)",   # server.py
    "/api/cad/stations": "stations and their tokens are for admins (Settings > Platform > Stations)",
    "/api/cad/stt-workers": "speech-to-text workers and their tokens are for admins (Settings > Platform > Speech-to-text > Workers)",
    "/api/cad/tapout": "Tapout's key is for admins (Settings > Platform > Stations > Tapout)",
    "/api/cad/metrics": "the station's signal metrics are for admins (Settings > Platform > Stations > Signal)",
    "/api/cad/intel": "the radio pre-alert rules are in Settings > Platform > Alerts > Intel",   # #411: rule phrases
    "/api/cad/intel/export.csv": "the intel export is for admins",           # notes, names, transcripts at once
    "/api/cad/intel/export.jsonl": "the intel export is for admins",
    "/api/cad/area/checks": "a phone's automatic duty checks are for admins (Settings > Users)",     # #1680
}

# Who may POST what (enforced only with a verified sign-in, see above): "read" = anyone signed in (a POST that changes
# nothing), "active" = anyone signed in whose account is active, never a deactivated one (a vote or a note on a radio
# pre-alert), "dispatch" = dispatchers and above (running calls), "app" = app admins and above (the department's
# Settings, lists, radio names), "platform" = platform admins only (the hub: secrets, tokens, spend, hardware, import).
# "section" = by /api/cad/settings/<section> (rbac.SECTION_TIER), "body" = by what the body sets (rbac.talkgroup_need).
# First match wins; a path not here is "platform". Every route says why in its comment (tests/test_roles.py: the
# route inventory fails on a POST path with no entry).
WRITES = (
    (re.compile(r"/api/cad/incident(?:/\d{1,9}(?:/(?:accept|dismiss|close|reopen|note|recommend|preview|dispatch|upgrade"
                r"|attach|link|unlink|keep|return|feed-use|auto-undo|ma-return|radio-responding|merge|separate))?)?"), "dispatch"),      # events, notes, dispatches, radio links
    (INCIDENT_CHANNEL, "dispatch"),                                         # an event's operating channel (opchannel.py)
    (NOTIF_KIND, "dispatch"),                                               # a notification's sub-type (notif.py)
    (STILL_OFF, "dispatch"),                                                # "Still offline?" (notices.py)
    (NOTIF_HYD, "app"),                                                     # ... its hydrants: hydrant edits are the app admins'
    (DISPATCH_MODE, "dispatch"),                                            # 60 Control / PCFD dispatching (#311)
    (UNIT, "dispatch"),                                                     # unit status on the board
    (PREALERT, "dispatch"),                                                 # a phone pre-alert that is nothing
    (AIRPORT_AIRCRAFT, "dispatch"),
    (AIRPORT_ALERT, "dispatch"),                                            # an airport pre-alert: an event, or nothing
    (HINT, "dispatch"),                                                     # a status suggested from the radio (#37)
    (OOS_NOTICE, "dispatch"),                                               # an out-of-service unit back in service
    (re.compile(r"/api/cad/intel/\d{1,9}/dismiss"), "dispatch"),             # a radio pre-alert that is nothing
    (re.compile(r"/api/cad/intel/\d{1,9}/feedback"), "active"),              # ... a vote on it: anyone signed in, active
    (INTEL_NOTES, "active"),                                                # ... a note on it: the same
    (INTEL_AIRCRAFT, "active"),                                             # ... its aircraft picked: as a note
    (re.compile(r"/api/cad/intel/notes/\d{1,9}/done"), "app"),              # ... a note acted on (the review queue)
    (re.compile(r"/api/cad/intel/notes/\d{1,9}/alias"), "app"),             # ... its heard words a common place's alias
    (re.compile(r"/api/cad/intel/notes/\d{1,9}"), "active"),                 # ... its edit: the author or an app admin (notes.py)
    (NOTICE_ACK, "active"),                                                 # a notice seen, one's own: anyone signed in
    (ALARM_ACK, "dispatch"),                                                # an emergency alarm seen (#128)
    (ALARM_CLEAR, "dispatch"),                                              # ... and resolved: its window closed
    (POSSIBLE_DISMISS, "dispatch"),                                         # a "possible mayday" line put away
    (REMINDER_ACK, "dispatch"),                                             # a reminder OK'd: quiet for everyone
    (re.compile(r"/api/cad/radio-id"), "dispatch"),                          # who a new FG1 radio is (#163)
    (BUILDINGS, "app"),                                                     # the department's own buildings (#1181)
    (PREMISE, "dispatch"),                                                  # premise notes: add, edit, expire, seen (#403)
    (PREPLAN, "dispatch"),                                                  # pre-plan points: add, edit, move, delete (#456)
    (DOCS, "dispatch"),                                                     # site documents: upload, edit, align, delete (#459)
    (HYDRANT, "app"),                                                       # hydrants: add, edit, move, remove, import (#799)
    (re.compile(r"/api/cad/streetview/open"), "read"),                      # a panorama opened: counted against the month's limit
    (re.compile(r"/api/incident/[^/]{1,80}/close"), "dispatch"),            # removed: answers 410 (server.py); the permission check still runs first
    (UNIT_STATION, "app"),                                                  # a unit's home station: Settings > Units
    (re.compile(r"/api/cad/settings/(?:channels|stt)"), "section"),         # Settings > Radios: record / transcribe / engine per
                                                                            # channel (platform), the AWS vocabulary + limit (stt: by action)
    (SETTINGS, "section"),                                                  # lists, units, dispatch, users, import ...: SECTION_TIER
    (re.compile(r"/api/cad/runcards(?:/delete)?"), "app"),                  # run cards: the department's response plans
    (re.compile(r"/api/cad/radios(?:/delete)?"), "app"),                   # the radio-ID registry: who a radio is
    (re.compile(r"/api/cad/radios/range(?:/delete)?"), "app"),             # ... another system's ID ranges (MRRS)
    (re.compile(r"/api/cad/outside-units"), "app"),                         # another department's unit: its name shown
    (DATASOURCE, "platform"),                                               # a data source's Refresh now (#186): outside pulls, rate limits
    (re.compile(r"/api/cad/perf/profile"), "platform"),                     # a CPU profile of the hub (#425, server.py)
    (re.compile(r"/api/cad/perf/mem"), "platform"),                         # memory tracing of the hub (memdiag.py)
    (STT_CORRECTION, "app"),                                                # a hand-corrected transcript (sttfix.py)
    (re.compile(r"/api/cad/adapter-password"), "platform"),                 # the station adapter's password (server.py)
    (re.compile(r"/api/cad/stations"), "platform"),                         # stations' tokens (sizeup/cloud/stations.py)
    (re.compile(r"/api/cad/stt-workers"), "platform"),                      # GPU workers' tokens (sizeup/cloud/sttworkers.py)
    (re.compile(r"/api/cad/tapout"), "platform"),                           # the ring detector's key (sizeup/cloud/tapout.py)
    (re.compile(r"/api/cad/health/dismiss"), "platform"),                   # Health's Dismiss: station health is the platform's
    (re.compile(r"/api/cad/profile"), "active"),                            # one's own company (#1273): the sign-in's row only
    (re.compile(r"/api/cad/devices"), "active"),                            # revoke a device: own, or an app admin's (#558)
    (DVR_PIN, "dispatch"),                                                  # keep recording a camera (#277)
    (DVR_CLIP, "dispatch"),                                                 # save a camera clip on an event (#323)
    (ATTACHMENT, "platform"),                                               # delete an event's attachment (#323): evidence
    (INCIDENT_AUDIO_DELETE, "platform"),                                    # delete an incident's radio audio (#440): evidence
    (re.compile(r"/api/(?:talkgroup|talkgroup-group)"), "body"),            # Main (app); record / tier / transcribe / alerts (platform)
    (re.compile(r"/api/mode"), "platform"),                                 # the station's radio mode (server.py)
    (re.compile(r"/api/retranscribe"), "platform"),                         # STT spend
    (re.compile(r"/api/adsb-receiver"), "platform"),                        # the ADS-B receiver
    (re.compile(r"/api/antenna-groups"), "platform"),                       # antenna groups (receivers)
    (re.compile(r"/api/sdr-replace"), "platform"),                          # a dongle replaced
    (re.compile(r"/api/airband-ab"), "platform"),                           # an on-air A/B of an airband dongle
    (re.compile(r"/api/reception"), "platform"),                            # a reception test drives the receivers
    (re.compile(r"/api/sources/reset"), "platform"),                        # an incident source's reset: a log-on on a shared account
    (re.compile(r"/api/station-mode(?:/test)?"), "platform"),               # the station's link settings (the hub refuses them)
)
READ_ACTIONS = {("/api/cad/settings/dispatch", "preview")}                  # the wording on a sample event (rbac.READ_SECTION_ACTIONS)
MAY = rbac.MAY
NO_CLIENT = ("", "")                     # (ip, browser) of a request: sizeup/web/server.py passes Cf-Connecting-Ip, User-Agent


# What a write that went through says in the person's activity (sizeup/cad/activity.py): route ->
# fn(match, body, result, cad) -> (summary, incident number) or None (it changed nothing: a preview, a
# recommendation). First match wins; a route not here is "Changed <route>". Never whole bodies: the
# names of what changed, not their values (a setting's value stays in the settings audit).

def _tail(path: str) -> str:
    return path.removeprefix("/api/cad/").removeprefix("/api/")


def _clip(v, n: int = 60) -> str:
    t = " ".join(str(v or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _number(c, iid) -> str:
    try:
        return c.store.incident(int(iid))["number"] or ""
    except (CadError, TypeError, ValueError):
        return ""


def _units(c, ids) -> str:
    by = {u["id"]: u["name"] for u in c.store.units()}
    return ", ".join(by.get(i, f"#{i}") for i in ids) if isinstance(ids, list) else ""


def _type(t: str, sub: str = "") -> str:
    return f"{t}/{sub}" if sub else t


def _created(m, b, o, c):
    n = o.get("number") or ""
    return f"Created {n} {_type(o.get('type', ''), o.get('subtype', ''))}".rstrip() + (f" at {o['address']}" if o.get("address") else ""), n


def _on_incident(m, b, o, c):
    iid, act = int(m.group(1)), m.group(2)
    n = _number(c, iid)
    ev = n or ("a 60 Control page" if act in ("dismiss", "accept", "reopen", "merge", "separate") else f"event {iid}")
    if act is None:                      # a quiet edit / one after close: said so, not read as a live change
        how = "Quiet edit (after close)" if o.get("status") == "closed" else "Quiet edit" if b.get("quiet") is True else "Edited"
        return f"{how} {ev}: {', '.join(k for k in b if k not in ('operator', 'quiet')) or 'nothing'}", n
    if act in ("recommend", "preview") or (act == "upgrade" and b.get("preview")):
        return None
    if act == "accept":
        return f"Accepted {ev}" + (f" as {_type(b.get('type', ''), b.get('subtype', ''))}" if b.get("type") else ""), n
    if act == "dismiss":
        return f"Dismissed {ev}" + (f": {_clip(b.get('reason'))}" if b.get("reason") else ""), n
    if act == "close":
        return f"Closed {ev}: {b.get('disposition', '')}", n
    if act == "feed-use":
        return f"Used the CAD feed's {_clip(b.get('field'), 20)} on {ev}", n
    if act == "merge":                   # a page's card into the feed's event (sizeup/cad/pagematch.py), or undone
        if b.get("undo") is True:
            return f"Undid the merge of {ev}: back in the queue", n
        return f"Merged {ev} into {_number(c, b['into']) or 'event ' + str(b['into'])}" if isinstance(b.get("into"), int) \
            else f"Merged {ev}", n
    if act == "separate":
        return f"Kept {ev} as its own call", n
    if act == "reopen":
        return f"Reopened {ev}" + (f": {o['status']}" if o.get("status") else ""), n
    if act == "note":
        tags = (o.get("units") or []) + [f"@{p['label']}" for p in o.get("places") or []]
        return f"Note on {ev}" + (f" ({', '.join(tags)})" if tags else "") + f": {_clip(b.get('text'))}", n
    if act == "dispatch":
        return f"Dispatched {ev}: {_units(c, b.get('unit_ids'))}" + (" (full response)" if b.get("full") else ""), n
    if act == "upgrade":
        what = [x for x in (_type(b.get("type", ""), b.get("subtype", "")) if b.get("type") else "",
                            _units(c, b.get("unit_ids")) if b.get("unit_ids") else "", "full response" if b.get("full") else "") if x]
        return f"Upgraded {ev}" + (f": {', '.join(what)}" if what else ""), n
    if act == "attach" and isinstance(o.get("as"), dict) and o["as"] and set(o["as"].values()) != {b.get("status")}:
        # each unit as it went on, when not all as asked (a third party: Dispatched); a plain attach's own units: attached
        groups: dict[str, list[str]] = {}
        for name in [x for x in _units(c, b.get("unit_ids")).split(", ") if x and x not in o["as"]]:
            groups.setdefault("", []).append(name)
        for name, st in o["as"].items():
            groups.setdefault(str(st), []).append(str(name))
        said = "; ".join(f"{', '.join(us)} " + ("attached" if not st else c.lists.status_phrase(st)
                                               + (" (not dispatched)" if c.lists.role(st) in ("enroute", "onscene") else ""))
                         for st, us in groups.items())
        return f"Added to {ev}: {said}" + (f"; moved {', '.join(o['moved'])}" if o.get("moved") else ""), n
    if act == "attach" and b.get("status"):
        return (f"Added {_units(c, b.get('unit_ids'))} to {ev} {c.lists.status_phrase(str(b['status']))} (not dispatched)"
                + (f"; moved {', '.join(o['moved'])}" if o.get("moved") else "")), n
    if act == "attach":
        return f"Attached {_units(c, b.get('unit_ids'))} to {ev}", n
    if act == "link":
        return f"Linked a transmission to {ev}", n
    if act == "unlink":
        return f"Removed a transmission from {ev}", n
    if act == "keep":
        return f"{'Stopped keeping' if b.get('undo') else 'Kept'} a transmission on {ev}", n
    if act == "ma-return":
        return (f"Released mutual aid units on {ev}: {', '.join(o.get('released') or [])}" if o.get("released")
                else f"Dismissed the mutual aid release on {ev}"), n
    if act == "radio-responding":
        return f"{'Set' if b.get('responding') else 'Dismissed'} {o.get('unit', '')} {o.get('what') or 'responding'} on {ev}", n
    if act == "auto-undo":
        return f"Undid an automatic step on {ev}", n
    if act == "return":
        return f"Returned {_units(c, [b.get('unit_id')])} to {ev} ({b.get('status', '')})", n
    return f"{act.capitalize()} {ev}", n


def _unit_status(m, b, o, c):
    n = o.get("incident_number") or (_number(c, b["incident_id"]) if b.get("incident_id") else "")
    return f"Set {o.get('name', '')} to {b.get('status', '')}" + (f" ({_clip(b['note'], 40)})" if b.get("note") else "") \
        + (f" on {n}" if n else "") + (f"; command from {', '.join(o['command_from'])}" if o.get("command_from") else ""), n


def _settings(m, b, o, c):
    sec, act = m.group(1), str(b.get("action") or "")
    if ((sec == "import" and act != "apply") or (sec == "dispatch" and act in ("preview", "voice_preview"))
            or (sec == "notif_rules" and act == "test")):
        return None
    if sec == "import":
        return "Changed settings: imported a settings file", ""
    if sec == "common_places":                     # counts only, never a name or an address
        if act == "preview":
            return None
        n = (o or {}).get("counts", {}).get("names")
        return f"Changed settings: common places {act}" + (f" ({n} names)" if act == "apply" and n is not None else ""), ""
    if sec == "users":
        who = o.get("name") or b.get("name") or ""
        if act == "add":
            return f"Changed settings: users: added {who} ({b.get('role') or 'dispatcher'})", ""
        if act == "edit":
            return f"Changed settings: users/{who} {', '.join(k for k in ('name', 'role', 'active', 'email', 'callsign') if k in b)}", ""
        return f"Changed settings: users/{who} {act}d", ""
    key = next((str(b[k]) for k in ("code", "key", "type", "name") if isinstance(b.get(k), (str, int)) and b.get(k) != ""), "")
    return f"Changed settings: {sec}{f'/{_clip(key, 40)}' if key else ''} {act}".rstrip(), ""


def _channels(m, b, o, c):
    act = str(b.get("action") or "")
    what = ", ".join(f"{k} {'on' if b[k] else 'off'}" if isinstance(b[k], bool) else f"{k} {b[k]}"
                     for k in ("record", "transcribe", "engine", "second") if b.get(k) is not None)
    if act == "reset":
        return f"Channel {_clip(b.get('key'), 30)}: back to the default", ""
    if act == "set_many":
        return f"Channels ({len(b.get('keys') or [])}): {what or 'no change'}", ""
    return f"Channel {_clip(b.get('key'), 30)}: {what or 'no change'}", ""


def _squelch(m, b, o, c):
    key = _clip(b.get("key"), 30)
    if str(b.get("action") or "") == "reset":
        return f"Squelch {key}: back to the default", ""
    what = ", ".join(f"{k} {'default' if b[k] is None else b[k]}" for k in ("open_db", "close_db", "min_open_s") if k in b)
    return f"Squelch {key}: {what or 'unchanged'}", ""


def _stt(m, b, o, c):
    act, key = str(b.get("action") or ""), str(b.get("key") or "")
    if act == "push":
        return "Pushed the speech-to-text vocabulary to Amazon Transcribe", ""
    if key == "vocabulary":
        return ("Changed the speech-to-text vocabulary" + (f" ({len(b['value'])} phrases)" if isinstance(b.get("value"), list)
                                                           else " (back to the default)")), ""
    return f"Changed the AWS monthly limit: {b.get('value') if act == 'set' else 'default'}", ""


def _premise(m, b, o, c):
    """A premise note (#403): its number and category, never its text or address (the Settings audit log has those)."""
    note = o.get("note") or {}
    nid = m.group(1) or note.get("id") or ""
    if m.group(2) == "ack":
        return f"Acknowledged address note {nid} on {o.get('number') or 'an event'}", o.get("number") or ""
    if m.group(1) is None:
        n = _number(c, b.get("incident_id")) if b.get("incident_id") not in (None, "") else ""
        return f"Added address note {nid} ({note.get('category', '')})" + (f" from {n}" if n else ""), n
    act = str(b.get("action") or "")
    if act in ("expire", "restore"):
        return f"{'Expired' if act == 'expire' else 'Restored'} address note {nid}", ""
    return f"Edited address note {nid}: {', '.join(k for k in b if k not in ('operator', 'action', '_may')) or 'nothing'}", ""


def _buildings(m, b, o, c):
    """One of our own buildings (#1181): what was done, and to which; never its name or address."""
    if m.group(1) == "preview":
        return None
    ids = ", ".join(str(x["id"]) for x in (o or {}).get("buildings") or [])
    return f"Buildings: {m.group(1)} {ids}".strip(), ""


def _preplan(m, b, o, c):
    """A pre-plan point (#456): its number and kind, never its label, note, building or point (the server log has this
    line; the Settings audit log has the rest)."""
    from sizeup.cad.preplan import KINDS
    p = o.get("point") or {}
    pid = m.group(1) or p.get("id") or ""
    if m.group(1) is None:
        n = _number(c, b.get("incident_id")) if b.get("incident_id") not in (None, "") else ""
        return f"Added pre-plan point {pid} ({KINDS.get(p.get('kind'), '')})" + (f" from {n}" if n else ""), n
    act = str(b.get("action") or "")
    if act in ("delete", "restore"):
        return f"{'Deleted' if act == 'delete' else 'Restored'} pre-plan point {pid}", ""
    changed = [k for k in o.get("changed") or [] if k not in ("lat", "lon", "bldg_key", "building_ref", "link")]
    moved = any(k in (o.get("changed") or []) for k in ("lat", "lon"))
    if moved and not changed:
        return f"Moved pre-plan point {pid}", ""
    return f"{'Moved and edited' if moved else 'Edited'} pre-plan point {pid}: {', '.join(changed) or 'nothing'}", ""


def _docs(m, b, o, c):
    """A site document (#459): its number and kind, never its title, file name, floor or corners."""
    from sizeup.cad.preplan_docs import KINDS
    d = o.get("doc") or {}
    did = m.group(1) or d.get("id") or ""
    if m.group(1) is None:
        n = _number(c, b.get("incident_id")) if b.get("incident_id") not in (None, "") else ""
        return f"Uploaded site doc {did} ({KINDS.get(d.get('kind'), '')})" + (f" from {n}" if n else ""), n
    if b.get("action") == "delete":
        return f"Deleted site doc {did}", ""
    changed = [k for k in o.get("changed") or [] if k != "corners"]
    if "corners" in (o.get("changed") or []):
        return f"Aligned site doc {did}" + (f" and edited: {', '.join(changed)}" if changed else ""), ""
    return f"Edited site doc {did}: {', '.join(changed) or 'nothing'}", ""


def _hydrant(m, b, o, c):
    """A hydrant (#799): its key and the names of what changed (the values are in the Settings audit log)."""
    if m.group(1) == "import":
        if b.get("action") != "apply":
            return None
        return f"Imported hydrants: {o.get('changed', 0)} changed, {o.get('new', 0)} new", ""
    key = m.group(1) or o.get("key") or ""
    if m.group(1) is None:
        return f"Added hydrant {key}", ""
    act = str(b.get("action") or "")
    if act in ("remove", "restore"):
        return f"{'Removed' if act == 'remove' else 'Restored'} hydrant {key}", ""
    changed = o.get("changed") or []
    moved = "lat" in changed or "lon" in changed
    rest = [k for k in changed if k not in ("lat", "lon")]
    if moved and not rest:
        return f"{'Moved' if act != 'reset_position' else 'Reset the position of'} hydrant {key}", ""
    return f"{'Moved and edited' if moved else 'Edited'} hydrant {key}: {', '.join(rest) or 'nothing'}", ""


def _prealert_at(o) -> str:
    from sizeup.prealert import _hms
    return _hms(o.get("at")) or "?"


def _toggles(b) -> str:
    return ", ".join([f"{k} {'on' if b[k] else 'off'}" for k in ("record", "main", "transcribe", "alerts")
                      if b.get(k) is not None] + ([f"tier {_clip(b['tier'], 12)}"] if b.get("tier") else []))


def _intel_note(m, b, o, c):
    """An intel note's change in the person's activity: which, never its words (sizeup/intel/notes.py)."""
    n = (o or {}).get("note") or {}
    tags = ", ".join(n.get("tags") or [])
    if m.re is INTEL_NOTES:
        return (f"Added a note on radio pre-alert {m.group(1)}" + (f" ({tags})" if tags else ""), "")
    if m.group(2) == "/alias":                 # (its common place and the words: in the settings audit)
        if b.get("remove"):
            return (f"Removed an alias of a common place from note {m.group(1)}", "") if (o or {}).get("removed") else None
        return (f"Added an alias to a common place from note {m.group(1)}", "") if (o or {}).get("added") else None
    if m.group(2):
        return (f"Marked note {m.group(1)} done" + (f": {_clip(b.get('done'), 40)}" if b.get("done") else " (not yet)"), "")
    if b.get("delete"):
        return (f"Deleted note {m.group(1)}", "")
    if (o or {}).get("unchanged"):
        return None
    return (f"Edited note {m.group(1)}" + (f" ({tags})" if tags else ""), "")


DOES = (
    (INTEL_AIRCRAFT, lambda m, b, o, c: (f"Picked the aircraft of radio pre-alert {m.group(1)}: "
                                         f"{_clip((o or {}).get('aircraft', {}).get('callsign') or b.get('hex'), 12)}", "")),
    (INTEL_NOTES, _intel_note),
    (INTEL_NOTE, _intel_note),
    (re.compile(r"/api/cad/incident"), _created),
    (INCIDENT_CHANNEL, lambda m, b, o, c: (f"{'Removed' if b.get('remove') else 'Added'} channel TG {_clip(b.get('talkgroup'), 12)} "
                                           f"on {_number(c, int(m.group(1))) or 'event ' + m.group(1)}",
                                           _number(c, int(m.group(1))))),
    (INCIDENT, _on_incident),
    (UNIT, _unit_status),
    (DISPATCH_MODE, lambda m, b, o, c: (f"Dispatch mode: {o.get('label') or _clip(b.get('mode'), 20)}", "")),
    (PREALERT, lambda m, b, o, c: (f"Dismissed the phone pre-alert of {_prealert_at(o)}"
                                   + (f": {_clip(b.get('reason'))}" if b.get("reason") else ""), "")),
    (AIRPORT_AIRCRAFT, lambda m, b, o, c: (
        f"{'Ruled out an aircraft for' if b.get('reject') else 'Picked the aircraft of'} the airport pre-alert: "
        f"{_clip(o.get('title'), 80)}", "")),
    (AIRPORT_ALERT, lambda m, b, o, c: (
        f"{'Accepted' if m.group(2) == 'accept' else 'Dismissed'} the airport pre-alert: {_clip(o.get('title'), 80)}"
        + (f" (event {(o.get('incident') or {}).get('number')})" if m.group(2) == "accept" and o.get("incident") else "")
        + (f": {_clip(b.get('reason'))}" if b.get("reason") else ""), (o.get("incident") or {}).get("number") or "")),
    (HINT, lambda m, b, o, c: (f"{'Accepted' if m.group(2) == 'accept' else 'Dismissed'} the radio's "
                               f"{o.get('name') or o.get('unit') or ''} {o.get('status', '')}".replace("  ", " ")
                               + (f" on {o['incident_number']}" if o.get("incident_number") else ""), o.get("incident_number") or "")),
    (OOS_NOTICE, lambda m, b, o, c: ((f"Put {o.get('name', '')} in service" if m.group(2) == "service"
                                      else f"Kept {o.get('name', '')} out of service")
                                     + f" ({_clip(o.get('what'), 60)})", "")),
    (NOTICE_ACK, lambda m, b, o, c: (f"Acknowledged notice {_number(c, m.group(1))}", _number(c, m.group(1)))),
    (ALARM_ACK, lambda m, b, o, c: (f"Acknowledged the emergency alarm: {_clip(o.get('who'), 30)} {o.get('what', '')} "
                                    f"on {o.get('channel', '')}".rstrip(), o.get("incident_number") or "")),
    (POSSIBLE_DISMISS, lambda m, b, o, c: ("Dismissed a possible mayday, not confirmed", "")),
    (REMINDER_ACK, lambda m, b, o, c: None if o.get("already") else (f"Reminder OK: {_clip(o.get('text'), 60)}",
                                                                      o.get("incident_number") or "")),
    (ALARM_CLEAR, lambda m, b, o, c: (f"All clear on the emergency alarm: {_clip(o.get('who'), 30)} {o.get('what', '')} "
                                      f"on {o.get('channel', '')}".rstrip(), o.get("incident_number") or "")),
    (re.compile(r"/api/cad/radio-id"), lambda m, b, o, c: (
        f"Radio {b.get('system', '')} {_clip(b.get('radio_id'), 12)} "
        + ("ignored" if b.get("ignore") is True else f"named {_clip(b.get('unit') or b.get('label'), 40)}")
        + (f" (its transmissions on {', '.join(o.get('linked') or [])})" if o.get("linked") else ""),
        (o.get("linked") or [""])[0])),
    (PREMISE, _premise),
    (PREPLAN, _preplan),
    (BUILDINGS, _buildings),
    (DOCS, _docs),
    (HYDRANT, _hydrant),
    (NOTIF_KIND, lambda m, b, o, c: (f"Notification sub-type: {_clip(b.get('kind'), 24) or 'from the rules'}",
                                     _number(c, m.group(1)))),
    (STILL_OFF, lambda m, b, o, c: (f"Still offline? {'Kept' if b.get('action') == 'keep' else 'Closed'}",
                                    _number(c, m.group(1)))),
    (NOTIF_HYD, lambda m, b, o, c: (f"Notification hydrants: {_clip(b.get('action'), 12)}"
                                    + (f" ({len(o.get('done') or [])})" if b.get("action") == "apply" else ""),
                                    _number(c, m.group(1)))),
    (UNIT_STATION, lambda m, b, o, c: (f"Changed settings: {o.get('name', '')} station {_clip(b.get('station'), 40) or 'unset'}", "")),
    (re.compile(r"/api/cad/settings/channels"), _channels),
    (re.compile(r"/api/cad/settings/stt"), _stt),
    (re.compile(r"/api/cad/settings/squelch"), _squelch),
    (re.compile(r"/api/cad/profile"), lambda m, b, o, c: ("Set my company", "")),
    (SETTINGS, _settings),
    (re.compile(r"/api/cad/runcards"), lambda m, b, o, c: (f"Changed settings: run card {_clip(b.get('type'), 50)} saved", "")),
    (re.compile(r"/api/cad/runcards/delete"), lambda m, b, o, c: (f"Changed settings: run card {_clip(b.get('type'), 50)} deleted", "")),
    (re.compile(r"/api/cad/radios"), lambda m, b, o, c: (f"Changed settings: radio {b.get('system', '')} {_clip(b.get('radio_id'), 12)}"
                                                         + (f" → {_clip(b.get('unit'), 12)}" if b.get("unit") else ""), "")),
    (re.compile(r"/api/cad/radios/delete"), lambda m, b, o, c: (f"Changed settings: radio {b.get('system', '')} "
                                                                f"{_clip(b.get('radio_id'), 12)} deleted", "")),
    (re.compile(r"/api/cad/radios/range"), lambda m, b, o, c: (f"Changed settings: radio range {b.get('system', '')} "
                                                               f"{_clip(b.get('lo'), 12)}–{_clip(b.get('hi'), 12)}"
                                                               f" → {_clip(b.get('label'), 60)}", "")),
    (re.compile(r"/api/cad/radios/range/delete"), lambda m, b, o, c: ("Changed settings: radio range deleted", "")),
    (re.compile(r"/api/cad/outside-units"), lambda m, b, o, c: (f"Changed settings: outside unit {_clip(o.get('code'), 32)}"
                                                                f" → {_clip(o.get('name'), 40)} · {_clip(o.get('department'), 40)}", "")),
    (DVR_PIN, lambda m, b, o, c: (f"{'Kept' if b.get('on') else 'Stopped keeping'} camera {m.group(1)} recording", "")),
    (DVR_CLIP, lambda m, b, o, c: (f"Saved a clip of camera {m.group(1)} to {_number(c, b.get('incident_id')) or 'an event'} "
                                   f"({_span(b)})", _number(c, b.get("incident_id")))),
    (ATTACHMENT, lambda m, b, o, c: (f"Deleted the {(o.get('attachment') or {}).get('kind', '')} attachment {m.group(1)} from "
                                     f"{_number(c, (o.get('attachment') or {}).get('incident_id')) or 'an event'}",
                                     _number(c, (o.get("attachment") or {}).get("incident_id")))),
    (INCIDENT_AUDIO_DELETE, lambda m, b, o, c: (f"Deleted the radio audio of {_number(c, m.group(1)) or 'an event'}",
                                                _number(c, m.group(1)))),
    (DATASOURCE, lambda m, b, o, c: (f"Refreshed data source: {_clip((o.get('source') or {}).get('name') or unquote(m.group(1)), 60)}", "")),
    (re.compile(r"/api/cad/perf/profile"), lambda m, b, o, c: (f"Profiled the hub's CPU ({_clip(b.get('seconds'), 6)} s)", "")),
    (re.compile(r"/api/cad/perf/mem"), lambda m, b, o, c: (f"Hub memory tracing: {_clip(b.get('do'), 8)}", "")),
    # never the body (it held the password): the version SSM gave, from the answer
    (re.compile(r"/api/cad/adapter-password"), lambda m, b, o, c: (f"Saved the station adapter password (v{int(o.get('version') or 0)})", "")),
    # the action and the id, never the answer (it holds the new token)
    (re.compile(r"/api/cad/stations"), lambda m, b, o, c: (
        f"Stations: {_clip(str(b.get('action') or '').replace('_', ' '), 20)}"
        + (f" {_clip(b.get('id'), 40)}" if b.get("id") else ""), "")),
    (re.compile(r"/api/cad/stt-workers"), lambda m, b, o, c: (
        f"STT workers: {_clip(str(b.get('action') or ''), 20)}"
        + (f" {_clip(b.get('id'), 40)}" if b.get("id") else ""), "")),
    (re.compile(r"/api/cad/tapout"), lambda m, b, o, c: (
        f"Tapout: {_clip(str(b.get('action') or ''), 20)}" + (f" {_clip(b.get('id'), 40)}" if b.get("id") else ""), "")),
    (re.compile(r"/api/talkgroup"), lambda m, b, o, c: (f"Talkgroup {_clip(b.get('source') or b.get('tg'), 40)}: {_toggles(b) or 'no change'}", "")),
    (re.compile(r"/api/talkgroup-group"), lambda m, b, o, c: (f"Talkgroups {_clip(b.get('group'), 40)}: {_toggles(b) or 'no change'}", "")),
    (re.compile(r"/api/mode"), lambda m, b, o, c: (f"Radio mode: {_clip(b.get('mode'), 30)}" + (f" ({_clip(b['sdr'], 30)})" if b.get("sdr") else ""), "")),
    (re.compile(r"/api/reception"), lambda m, b, o, c: (
        (f"Reception test started: {_clip(', '.join(map(str, b.get('jobs') or [b.get('job')])), 40)} on SDR {_clip(b.get('sdr'), 30)}"
         + (f", pausing {_clip(b.get('pause'), 30)}" if b.get("pause") else "")) if b.get("action") == "start"
        else "Reception test stopped" if b.get("action") == "stop" else "Reception test: antenna note", "")),
    (re.compile(r"/api/adsb-receiver"), lambda m, b, o, c: ((f"Named SDR {_clip(b.get('sdr'), 30)} the ADS-B receiver"
                                                            if b.get("sdr") else "Unnamed the ADS-B receiver's SDR"), "")),
    (re.compile(r"/api/antenna-groups"), lambda m, b, o, c: ("Antenna groups: " + (_clip("; ".join(
        f"{g.get('name')} ({len(g.get('sdrs') or [])} SDRs: {' > '.join(map(str, g.get('jobs') or []))}"
        + (f"; parked {', '.join(map(str, g.get('parked')))}" if isinstance(g.get("parked"), list) and g.get("parked")
           else "") + ")"
        for g in b.get("groups") or [] if isinstance(g, dict)), 300) or "none")
        + (f" · confirmed: {_clip(b.get('confirm'), 300)}" if isinstance(b.get("confirm"), str) and b.get("confirm") else ""), "")),
    (re.compile(r"/api/sdr-replace"), lambda m, b, o, c: (
        (f"Used new SDR {_clip(b.get('new'), 32)} for gone SDR {_clip(b.get('missing'), 32)}"
         + (f" ({_clip(', '.join(map(str, o.get('jobs') or [])), 60)})" if isinstance(o, dict) and o.get("jobs") else "")
         + (f", group {_clip(o.get('group'), 24)}" if isinstance(o, dict) and o.get("group") else ""))
        if b.get("action", "use") == "use"
        else f"Took gone SDR {_clip(b.get('missing'), 32)} out of its antenna group" if b.get("action") == "drop"
        else f"New dongle for gone SDR {_clip(b.get('missing'), 32)}: not now", "")),
    (re.compile(r"/api/retranscribe"), lambda m, b, o, c: ("Retranscribe: every recording" if b.get("all")
                                                           else f"Retranscribe: {len(b.get('ids') or [])} recordings", "")),
)


def _span(b) -> str:
    try:
        s = float(b["to"]) - float(b["from"])
        return f"{int(s // 60)}:{int(s % 60):02d}"
    except (KeyError, TypeError, ValueError):
        return "?"


def summarize(path: str, body: dict, out, c) -> tuple[str, str] | None:
    """(summary, incident number) for a write that went through, None: nothing to record."""
    o = out if isinstance(out, dict) else {}
    try:
        for rx, fn in DOES:
            if m := rx.fullmatch(path):
                return fn(m, body, o, c)
    except Exception as e:      # a summary never breaks the write it describes
        c.log(f"CAD activity: no summary for {path} ({errkind(e)})")
    return f"Changed {_tail(path)}", ""


def needs(path: str, body: dict | None = None) -> str:
    """"read" | "active" | "dispatch" | "app" | "platform": what a POST to path needs. Not listed: platform. A mixed
    route is told by its body (a settings section's action, a talkgroup's switches): no body, the higher."""
    if body is not None and isinstance(body.get("action"), str) and (path, body["action"]) in READ_ACTIONS:
        return "read"
    need = next((need for rx, need in WRITES if rx.fullmatch(path)), "platform")
    if need == "section":
        return rbac.section_need(SETTINGS.fullmatch(path).group(1), body)
    if need == "body":
        return rbac.talkgroup_need(body)
    return need


def _json(code: int, obj) -> tuple[int, bytes, str]:
    return code, json.dumps(obj, separators=(",", ":")).encode(), JSON


class CadApi:
    def __init__(self, cad: Cad):
        self.cad = cad

    def permit(self, path: str, who, body: dict | None = None, st: dict | None = None,
               client: tuple[str, str] = NO_CLIENT) -> tuple[int, bytes, str] | None:
        """None when this POST may go ahead; else the 403 (in who's activity, so logged: who, what).
        Nothing is checked without a verified person (who: sizeup/cloud/access.py Identity)."""
        if who is None or not who.email:
            return None
        try:
            st = st or self.cad.settings.standing(who.email)
        except CadError as e:
            self.refused(path, who, f"signed in as {who.email}: {e}", client)
            return _json(403, {"error": f"signed in as {who.email}: {e}"})
        need = needs(path, body)
        if path == "/api/cad/devices" and getattr(self.cad, "devices", None) is None:
            need = "platform"              # the app's sign-in is off: no such write, classified as any unknown path
        if rbac.allows(st, need):          # ("active": any signed-in person's write, never a deactivated one's)
            m = SETTINGS.fullmatch(path)
            if not (m and m.group(1) == "users" and body is not None and st["may"] != "platform_admin"
                    and self._platform_user_touch(body)):
                return None
            need = "platform"              # a users write that grants or touches a platform admin: only a platform admin's
        ask = f" (ask {', '.join(st['admins'])})" if st["admins"] else ""
        if not st["active"]:
            why = f"Account deactivated{ask}"
        else:
            why = f"{rbac.TITLE.get(need, 'Not allowed')} (you: {st['role']})"
        self.refused(path, who, f"needs {need}; {st['role']}{'' if st['active'] else ', deactivated'}", client)
        return _json(403, {"error": why})

    def _platform_user_touch(self, body: dict) -> bool:
        """A users write that grants platform_admin or changes a platform admin's row (what an app admin may not). The
        same rule is in Settings._users_op, where it counts for a direct call too."""
        role = body.get("role")
        if role is not None and (not isinstance(role, str) or rbac.role_of(role) == "platform_admin"):
            return True                    # (a role that isn't a string is no role any op takes: the higher)
        oid = body.get("id")
        if isinstance(oid, int) and not isinstance(oid, bool):
            try:
                return rbac.role_of(self.cad.settings._operator(oid)["role"]) == "platform_admin"
            except CadError:
                return False
        return False

    # -- activity (sizeup/cad/activity.py): only for a verified person -----------------------------------

    def visit(self, who, client: tuple[str, str] = NO_CLIENT, route: str = "") -> None:
        """Every request from someone signed in (server.py): their sign-in, when they were last seen."""
        if who is None or not who.email:
            return
        try:
            self.cad.activity.visit(who.email, who.session, *client, route)
        except Exception as e:           # never in the way of the request
            self.cad.log(f"CAD activity: {who.email}: {errkind(e)}")

    def did(self, path: str, who, body: dict | None = None, out=None, client: tuple[str, str] = NO_CLIENT) -> None:
        """A write that went through (here or server.py's own POSTs), in who's activity."""
        if who is None or not who.email:
            return
        said = summarize(path, body or {}, out, self.cad)
        if said is not None:                     # the summary (a note's words, a nature, a disposition, a name) stays in
            self.cad.activity.record(who.email, "action", f"POST {path}", said[0], said[1], True, *client,  # this table:
                                     logged="action")                                      # the server log, the route


    def refused(self, path: str, who, why: str, client: tuple[str, str] = NO_CLIENT) -> None:
        m = INCIDENT.fullmatch(path)
        self.cad.activity.record(who.email, "refused", f"POST {path}", f"Refused: {_tail(path)} ({why})",
                                 _number(self.cad, m.group(1)) if m else "", False, *client)

    def _activity(self, q: dict, who, csv: bool = False) -> tuple[int, bytes, str]:
        """GET /api/cad/activity, /api/cad/export/activity.csv: a platform admin anyone's, anyone else their own."""
        def one(k: str) -> str:
            return (q.get(k) or [""])[0].strip()
        email, kind = one("email").lower()[:254], one("kind")
        if kind and kind not in KINDS:
            return _json(400, {"error": f"kind: one of {', '.join(KINDS)}"})
        try:
            since = float(one("since")) if one("since") else None
            limit = CSV_MAX_ROWS if csv else min(int(one("limit")) if one("limit") else 200, MAX_ROWS)
        except ValueError:
            return _json(400, {"error": "since: unix seconds, limit: a number"})
        everyone = who is None or not who.email or rbac.reaches(self.cad.settings.standing(who.email)["may"], "platform")
        if not everyone:
            if csv:
                return _json(403, {"error": "Platform admins only"})
            if email and email != who.email:
                return _json(403, {"error": "Platform admins only"})
            email = who.email
        act = self.cad.activity
        rows = act.rows(email, kind, since, limit)
        if csv:
            return 200, act.csv(rows), "text/csv; charset=utf-8"
        return _json(200, {"rows": rows, "seen": act.seen("" if everyone else who.email), "all": everyone, "email": email})

    def _datasources(self, q: dict, who) -> tuple[int, bytes, str]:
        """GET /api/cad/datasources: admins and dispatchers (Settings > Data sources, #186)."""
        if who is not None and who.email and self.cad.settings.standing(who.email)["may"] not in DS_READERS:
            return _json(403, {"error": "Admins and dispatchers only"})
        ds = self.cad.datasources
        if ds is None:
            return _json(200, {"configured": False, "rev": "", "sources": [], "groups": [], "choices": []})
        out = ds.public() | {"configured": True}
        if (q.get("rev") or [""])[0] == out["rev"]:
            return _json(200, {"rev": out["rev"], "same": True})
        return _json(200, out)

    def _search(self, q: dict, who, csv: bool = False) -> tuple:
        """GET /api/cad/search(.csv): the Search page (#403). Anyone signed in may search what they may already open; the
        CSV is admins' (ADMIN_READS). The first page of each search with a filter, and every CSV, is in the person's
        activity (kind "search": the filters and the count); the server log says only that they searched and the count
        (the filters can hold an address or a name)."""
        from sizeup.cad.history import csv_rows
        h = self.cad.addrs
        f = h.parse_query(q)
        out = h.search(f, csv=csv)
        if not csv and (where := ((q.get("where") or [""])[0] or "").strip()[:120]):
            out["notices"] = self.cad.notices.at_address(where)    # what is out at that building (notices.py)
        if who is not None and who.email and (csv or (f["page"] == 0 and h.filtered(f))):
            n = out["total"]
            self.cad.activity.record(who.email, "search", f"GET /api/cad/search{'.csv' if csv else ''}",
                                     ("CSV: " if csv else "") + h.summary(f, n),
                                     logged=f"{'CSV: ' if csv else ''}Searched: {n} result{'s' if n != 1 else ''}")
        if csv:
            name = f"search-{datetime.now(TZ).strftime('%Y%m%d-%H%M')}.csv"
            return 200, csv_rows(out["rows"], self.cad.lists), "text/csv; charset=utf-8", {
                "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"}
        return _json(200, out)

    def _buildings_get(self, what: str | None, q: dict, who) -> tuple:
        """GET /api/cad/buildings(?state=), /<id>, /at?lat=&lon= | ref=, /history?id= (docs/buildings-api.md): anyone
        signed in."""
        own = self.cad.own_buildings
        if what is None:
            out = own.listing((q.get("state") or [""])[0][:20], self._may(who))
        elif what == "at":
            out = own.at(q)
        elif what == "history":
            out = own.history(q)
        else:
            out = own.one(int(what))
        return 200, json.dumps(out, separators=(",", ":")).encode(), JSON, {"Cache-Control": "no-store"}

    def _preplan(self, path: str, query: str, who) -> tuple:
        """GET /api/cad/preplan(?bbox= | incident= | where= | all), /preplan/where (the editor's: dispatchers and admins)
        and /preplan.csv (admins, ADMIN_READS: in the person's activity, kind "search"). The layer's answer has an ETag
        of the write generation, the reader's standing and the query (304 when unchanged: server.py _send); a call's
        points have none (they follow the call's address, pin and status)."""
        may, q = self._may(who), parse_qs(query)
        pp = self.cad.preplan
        if path == "/api/cad/preplan/where":
            if may == "viewer":
                return _json(403, {"error": "placing a pre-plan point is for dispatchers and admins"})
            return _json(200, pp.preview(q, may))
        if path == "/api/cad/preplan.csv":
            data, n = pp.csv()
            if who is not None and who.email:
                self.cad.activity.record(who.email, "search", "GET /api/cad/preplan.csv", f"CSV: pre-plan points: {n}")
            name = f"preplan-{datetime.now(TZ).strftime('%Y%m%d-%H%M')}.csv"
            return 200, data, "text/csv; charset=utf-8", {"Content-Disposition": f'attachment; filename="{name}"',
                                                          "Cache-Control": "no-store"}
        etag = pp.etag(query, may)
        try:
            out = pp.get(q, may)
        except PermissionError as e:
            return _json(403, {"error": f"Admins only: {e}"})
        h = {"ETag": etag, "Cache-Control": "private, no-cache"} if etag else {"Cache-Control": "no-store"}   # a call's: never a 304
        return 200, json.dumps(out, separators=(",", ":")).encode(), JSON, h

    def _hydrants_get(self, path: str, query: str, who) -> tuple:
        """GET /api/cad/hydrants/<key> (anyone signed in: the card and its history), the list and the CSV (admins:
        ADMIN_READS has checked them; the CSV in the person's activity, kind "search"). Never cached: the overlay moves."""
        may, q = self._may(who), parse_qs(query)
        hy = self.cad.hydrants
        nostore = {"Cache-Control": "no-store"}
        if path == "/api/cad/hydrants.csv":
            data, n = hy.csv(q)
            if who is not None and who.email:
                self.cad.activity.record(who.email, "search", "GET /api/cad/hydrants.csv", f"CSV: hydrants: {n}")
            name = f"hydrants-{datetime.now(TZ).strftime('%Y%m%d-%H%M')}.csv"
            return 200, data, "text/csv; charset=utf-8", {"Content-Disposition": f'attachment; filename="{name}"', **nostore}
        if path == "/api/cad/hydrants":
            return 200, json.dumps(hy.listing(q), separators=(",", ":")).encode(), JSON, nostore
        m = HYDRANT.fullmatch(path)
        if m.group(1) == "import":
            return 405, b'{"error":"POST"}', JSON
        if m.group(1) == "search":                     # #840: the Search view's Hydrants tab (anyone signed in)
            one = lambda k: ((q.get(k) or [""])[0] or "").strip()          # noqa: E731
            try:
                limit = int(one("limit") or hydrants_mod.SEARCH_LIMIT)
            except ValueError:
                return _json(400, {"error": "limit: a number"})
            return 200, json.dumps(hy.search(one("q")[:120], limit), separators=(",", ":")).encode(), JSON, nostore
        try:
            out = hy.one(m.group(1), may)
        except CadError as e:
            return _json(404, {"error": str(e)})
        return 200, json.dumps(out, separators=(",", ":")).encode(), JSON, nostore

    def _stt_fix(self, path: str, query: str, who) -> tuple:
        """The hand-corrected transcripts (sizeup/cad/sttfix.py): admins only. The counts and the JSONL are in ADMIN_READS
        (read_refused has checked them); one transmission's is checked here. The export is in the person's activity
        (kind "search": the count only) and never cached."""
        if self._may(who) != "admin":
            return _json(403, {"error": "Admins only: transcript corrections are for admins"})
        fx = self.cad.stt_fix
        if m := STT_CORRECTION.fullmatch(path):
            return _json(200, fx.get(m.group(1)))
        if path == "/api/cad/stt/corrections":
            return _json(200, fx.counts())
        data, n, more = fx.export_jsonl(parse_qs(query))
        if who is not None and who.email:
            self.cad.activity.record(who.email, "search", "GET /api/cad/stt/corrections.jsonl",
                                     f"JSONL: transcript corrections: {n}{' (truncated)' if more else ''}")
        name = f"stt-corrections-{datetime.now(TZ).strftime('%Y%m%d-%H%M')}.jsonl"
        return 200, data, "application/x-ndjson; charset=utf-8", {"Content-Disposition": f'attachment; filename="{name}"',
                                                                  "Cache-Control": "no-store", **more}

    def _docs_get(self, path: str, query: str, who) -> tuple:
        """GET /api/cad/preplan/docs(?incident= | where=), /docs/<id>, /docs/<id>/file | plan (#459): anyone signed in
        and active (a deactivated person: no); an admin-only document: admins (anyone else: 404, as if none). A file:
        streamed by the hub from the store (never a link to it), with its type, Content-Disposition, nosniff, no-store,
        no-referrer and a CSP that runs nothing (sandbox for pictures); 503 when every download slot is taken."""
        may = self._doc_reader(who)
        if may is None:
            return _json(403, {"error": "Account deactivated"})
        docs, q = self.cad.preplan_docs, parse_qs(query)
        try:
            if path == "/api/cad/preplan/docs":
                try:
                    out = docs.get(q, may, every=self._may(who) == "admin")
                except PermissionError as e:
                    return _json(403, {"error": f"Admins only: {e}"})
                return 200, json.dumps(out, separators=(",", ":")).encode(), JSON, {"Cache-Control": "no-store"}
            if m := DOCS.fullmatch(path):
                return _json(200, docs.one(int(m.group(1)), may))
            if m := DOC_THUMB.fullmatch(path):
                return 200, docs.thumb(int(m.group(1)), may), "image/jpeg", {
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
            if m := DOC_FILE.fullmatch(path):
                f = docs.file(int(m.group(1)), m.group(2), may, who.email if who is not None else "",
                              dl=(q.get("dl") or [""])[0] == "1")
        except CadError as e:
            from sizeup.cad.preplan_docs import Busy
            msg = str(e)
            if isinstance(e, Busy):
                return 503, json.dumps({"error": msg}).encode(), JSON, {"Retry-After": "2", "Cache-Control": "no-store"}
            return _json(404 if msg.startswith("no ") else 400, {"error": msg})
        if not DOC_FILE.fullmatch(path):
            return 404, b"not found\n", "text/plain"
        csp = ("default-src 'none'; frame-ancestors 'self'" if f["ctype"] == "application/pdf"
               else "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox; frame-ancestors 'self'")
        return 200, f["stream"], f["ctype"], {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
                                              "X-Content-Type-Options": "nosniff", "Content-Disposition": f["disposition"],
                                              "Content-Security-Policy": csp}

    def _doc_reader(self, who) -> str | None:
        """A site document reader's standing: "admin" | "dispatcher" | "viewer"; None: deactivated (no documents). Without
        a verified person (all-in-one, a dev box): "viewer" (never an admin-only document)."""
        if who is None or not who.email:
            return "viewer"
        try:
            st = self.cad.settings.standing(who.email)
        except CadError:
            return None
        return rbac.content_may(st["may"]) if st["active"] else None

    def upload(self, path: str, header: str, raw: bytes, who=None, client: tuple[str, str] = NO_CLIENT) -> tuple:
        """POST /api/cad/preplan/docs (#459): the file as the body, its details in the X-Sizeup-Doc header (server.py:
        after permit(), up to 25 MB). The same checks as post(): the person's standing, the operator, their activity."""
        from sizeup.cad.preplan_docs import meta_of
        c = self.cad
        signed = who is not None and bool(who.email)
        try:
            body = meta_of(header)
            if signed:
                st = c.settings.standing(who.email)
                if refused := self.permit(path, who, body, st, client):
                    return refused
                body["operator"] = st["operator"]
                body["_may"] = rbac.content_may(st["may"])
            else:
                body["_may"] = "dispatcher"        # all-in-one (roles not enforced): an editor, never an admin
            out = c.preplan_docs.upload(body, raw)
        except CadError as e:
            return _json(400, {"error": str(e)})
        self.did(path, who, body, out, client)
        return _json(200, out)

    def _may(self, who) -> str:
        """The viewer's standing for what they may read (premise notes' categories, #403): "admin" | "dispatcher" |
        "viewer"; without a verified person (all-in-one) nothing is checked: "admin"."""
        if who is None or not who.email:
            return "admin"
        try:
            return rbac.content_may(self.cad.settings.standing(who.email)["may"])
        except CadError:
            return "viewer"

    def _app_roles_of(self, who) -> str | None:
        """Whose app role the viewer may read (#1273): None, everyone's (an admin, or nothing is checked); else their
        own email ("" : nobody's)."""
        if who is None or not who.email:
            return None
        try:
            st = self.cad.settings.standing(who.email)
        except CadError:
            return ""
        return None if rbac.reaches(st["may"], "app") else st["email"]

    def read_refused(self, path: str, who) -> tuple[int, bytes, str] | None:
        """A GET in ADMIN_READS from someone below its tier (READ_TIER): the 403; else None (nothing is checked without
        a verified person, as with the POSTs)."""
        why = ADMIN_READS.get(path)
        if why is None or who is None or not who.email:
            return None
        need = rbac.READ_TIER.get(path, "platform")
        try:
            if rbac.reaches(self.cad.settings.standing(who.email)["may"], need):
                return None
        except CadError:
            pass
        return _json(403, {"error": f"{rbac.TITLE[need]}: {why}"})

    def _prealert_info(self, kind: str, pid: int, who) -> tuple[int, bytes, str]:
        """GET /api/cad/prealerts/<kind>/<id>: the context bundle (sizeup/context_bundle.py). Fails closed: a verified
        sign-in (or a CAD that broadcasts context on purpose), as the radio pre-alerts and their transcripts."""
        from sizeup import context_bundle
        if not sourcekeys.may_see_context(self.cad.comms.context_broadcast):
            return _json(403, {"error": "pre-alert details need a sign-in (Cloudflare Access)"})
        try:
            out = context_bundle.build(self.cad, kind, pid, admin=self._admin(who),
                                       may=self._may(who))
        except context_bundle.NotFound as e:
            return _json(404, {"error": str(e)})
        return 200, json.dumps(out, separators=(",", ":"), default=str).encode(), JSON, {"Cache-Control": "no-store"}

    def _intel_export(self, fmt: str, query: str, who) -> tuple:
        """GET /api/cad/intel/export.csv | .jsonl: admins (ADMIN_READS), signed in; in their activity (kind "search":
        the count only, never the notes). Names and what was said: it leaves the hub only as this download."""
        if not sourcekeys.may_see_context(self.cad.comms.context_broadcast) or not self._admin(who):
            return _json(403, {"error": "Admins only: the intel export is for admins (signed in)"})
        data, n = self.cad.intel_admin.notes.export(parse_qs(query), fmt)
        self.cad.activity.record(who.email, "search", f"GET /api/cad/intel/export.{fmt}",
                                 f"Intel export ({fmt.upper()}): {n} event{'s' if n != 1 else ''}",
                                 logged=f"Intel export: {n} event{'s' if n != 1 else ''}")
        name = f"intel-{datetime.now(TZ).strftime('%Y%m%d-%H%M')}.{fmt}"
        ctype = "text/csv; charset=utf-8" if fmt == "csv" else "application/x-ndjson; charset=utf-8"
        return 200, data, ctype, {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"}

    def _operator(self, who) -> str:
        """The signed-in reader's operator name (what their POSTs are recorded as), "" for none."""
        if who is None or not who.email:
            return ""
        try:
            return str(self.cad.settings.standing(who.email)["operator"] or "")
        except CadError:
            return ""

    def _admin(self, who) -> bool:
        """A verified admin (with nobody verified: no, the shadow and log pre-alerts stay hidden)."""
        if who is None or not who.email:
            return False
        try:
            return rbac.reaches(self.cad.settings.standing(who.email)["may"], "app")
        except CadError:
            return False

    def _rig_people(self, follow, who) -> tuple:
        """GET /api/cad/rigs/people: the app's `people` (follow.Follow.people: its rules are all there), for whoever the
        app would give it to: a person signed in and active. Its own request, not the state, which everyone shares."""
        try:          # (the app's own test, handler.py: a deactivated account never, a hub with no admin yet included)
            ok = who is not None and bool(who.email) and self.cad.settings.standing_readonly(who.email)["active"]
        except CadError:
            ok = False
        if not ok:
            return _json(403, {"error": f"{rbac.TITLE['active']}: who is on the way"})
        body = json.dumps({"people": self.cad.street_people(follow.people())}, separators=(",", ":")).encode()
        return 200, body, JSON, {"Cache-Control": "no-store"}

    def _responders(self, service, query: str, who) -> tuple:
        """GET /api/cad/responders[?call=<id>]: who is coming to the open calls (and to `call`, one that is closed) and
        who is on duty (ResponderService.console), for any signed-in person whose account is active: the levels of
        sizeup/rbac.py, looked up without writing. 304 with the ETag of what they already have."""
        try:
            ok = who is not None and bool(who.email) and rbac.allows(self.cad.settings.standing_readonly(who.email), "active")
        except CadError:
            ok = False
        if not ok:
            return _json(403, {"error": f"{rbac.TITLE['active']}: who is responding"})
        asked = (parse_qs(query).get("call") or [""])[0]
        out = service.console(int(asked) if re.fullmatch(r"\d{1,12}", asked, re.ASCII) else None)
        body = json.dumps(out, separators=(",", ":"), sort_keys=True).encode()
        return 200, body, JSON, {"ETag": f'"{hashlib.sha256(body).hexdigest()[:16]}"', "Cache-Control": "private, no-cache"}

    def _area_checks(self, service, query: str, who) -> tuple:
        """GET /api/cad/area/checks?person=<id>: that person's phone's automatic duty checks, newest first (ADMIN_READS
        has checked who asks); in the reader's activity."""
        person = (parse_qs(query).get("person") or [""])[0]
        if not re.fullmatch(r"\d{1,12}", person, re.ASCII):
            return _json(400, {"error": "person: an id"})
        checks = service.checks.of(person)
        if who is not None and who.email:
            self.cad.activity.record(who.email, "search", "GET /api/cad/area/checks",
                                     f"Automatic duty checks of person {person}: {len(checks)}")
        body = json.dumps({"person": person, "checks": checks}, separators=(",", ":")).encode()
        return 200, body, JSON, {"Cache-Control": "no-store"}

    def _notify(self, who) -> tuple[int, bytes, str]:
        """GET /api/cad/notify: Settings > Platform > Alerts > Pushes, admins only (ADMIN_READS: a topic's name is its
        only secret)."""
        p = getattr(self.cad, "pushes", None)
        return _json(200, {"configured": False} if p is None else {"configured": True, **p.page()})

    def _streetview(self) -> tuple[int, bytes, str, dict]:
        """GET /api/cad/streetview (static/streetview.js): the browser key, asked once when a map first offers street
        view. Only the key goes out (it works only from the hub's address); never cached, never in a log."""
        key = getattr(self.cad.s, "streetview_key", "") or ""
        out = {"provider": "google", "key": key} if key else {"provider": ""}
        return 200, json.dumps(out, separators=(",", ":")).encode(), JSON, {"Cache-Control": "no-store"}

    def _dvr_pin(self, cid: str, body: dict) -> dict:
        """POST /api/cad/cameras/<id>/dvr/pin {on}: keep recording this camera until unpinned, or stop (#277)."""
        fn = getattr(self.cad, "dvr_pin", None)
        if fn is None:
            raise CadError("no camera recording here")
        if not isinstance(body.get("on"), bool):
            raise CadError("on: true or false")
        try:
            return {"ok": True, "dvr": fn(cid, body["on"])}
        except KeyError:
            raise CadError(f"no camera {cid}") from None
        except ValueError as e:
            raise CadError(str(e)) from None

    def _ds_refresh(self, key: str, body: dict) -> dict:
        """POST /api/cad/datasources/<key>/refresh: started (the row), in the Settings audit log too."""
        ds = self.cad.datasources
        if ds is None:
            raise CadError("no data sources here (the CAD of record has them)")
        src = ds.get(key)
        if src is None:
            raise CadError(f"no data source {key!r}")
        before = ds.row(key)["last_fetched"]
        row = ds.refresh(key, by=str(body.get("operator") or ""))
        was = datetime.fromtimestamp(before, TZ).isoformat(timespec="seconds") if before else "never"
        self.cad.settings.note(str(body.get("operator") or ""), "system", f"datasources/{key}", f"last fetched {was}", src.action)
        return {"ok": True, "running": row["running"], "source": row}

    def _logs(self, path: str, query: str, who) -> tuple[int, bytes, str]:
        """GET /api/cad/logs (Logs Insights, bounded) and /api/cad/logs/status: the hub's only, and only for an admin
        with a verified sign-in (stricter than ADMIN_READS, so not in it: never without one)."""
        sl = getattr(self.cad, "station_logs", None)
        if sl is None:
            return _json(404, {"error": "logs are on the hub"})
        if who is None or not getattr(who, "email", ""):
            return _json(403, {"error": "Admins only: sign in"})
        try:
            if not rbac.reaches(self.cad.settings.standing(who.email)["may"], "platform"):
                return _json(403, {"error": "Platform admins only: the logs (Settings > Platform > Health > Logs)"})
        except CadError:
            return _json(403, {"error": "Platform admins only: the logs (Settings > Platform > Health > Logs)"})
        from sizeup.cloud.cwlogs import LogsError
        if path.endswith("/status"):
            return _json(200, sl.status())
        try:
            return _json(200, sl.query(parse_qs(query)))
        except LogsError as e:
            return _json(e.status, {"error": str(e)})

    def _models_panel(self) -> dict:
        """Settings' speech models panel (sizeup/sttmodels.py) with each channel's champion/challenger board (#869)."""
        out = self.cad.stt_models.panel()
        board = getattr(self.cad, "stt_challenges", None)
        if board is not None:
            out["challenges"] = board()
        shadows = getattr(self.cad, "stt_shadows", None)           # (#878: AWS channels' GPU candidates vs AWS)
        if shadows is not None:
            out["shadows"] = shadows()
        return out

    def _models_audit(self, op: str, key: str, old: dict, new: dict) -> None:
        """A channel's model fields changed, in the Settings audit (Radios)."""
        for f in ("model", "context", "callsigns", "challenger", "pct", "shadow"):
            if old.get(f) != new.get(f):
                said = lambda v: (", ".join(v) if isinstance(v, list)                          # noqa: E731
                                  else "default" if v in (None, "") else f"{v:g}" if isinstance(v, float) else str(v))
                self.cad.settings.note(op, "radios", f"stt_models/{key}/{f}", said(old.get(f)), said(new.get(f)))

    def _signed_admin(self, who) -> str | None:
        """None when who is a platform admin with a verified sign-in; else why not (the 403's text)."""
        if who is None or not getattr(who, "email", ""):
            return "Platform admins only: sign in"
        try:
            return None if rbac.reaches(self.cad.settings.standing(who.email)["may"], "platform") else "Platform admins only"
        except CadError:
            return "Platform admins only"

    def _devices(self, who, body: dict | None = None) -> tuple[int, bytes, str]:
        """GET /api/cad/devices, POST {action: revoke, id}: Settings > Users: devices (the app's sign-in, #558,
        sizeup/api/v1/devadmin.py). An admin sees and revokes anyone's, anyone signed in their own. The hub's only."""
        svc = getattr(self.cad, "devices", None)
        if svc is None or who is None or not who.email:
            return _json(404, {"error": "the app's devices are the hub's, for a signed-in person"})
        from sizeup.api.v1 import devadmin
        may = self.cad.settings.standing(who.email)["may"]
        admin = rbac.reaches(may, rbac.SECTION_TIER["users"])          # devices are the people's: the users tier
        if body is None:
            chosen = {r["rig_phone"] for r in self.cad.store.q(
                "SELECT rig_phone FROM operators WHERE rig_unit != '' AND rig_phone != ''")}
            return _json(200, devadmin.listing(svc, who.email, admin, chosen, self._alert_setups()))
        did = body.get("id")
        if (admin and may != "platform_admin" and isinstance(did, str)
                and self._platform_device(svc, did, who.email)):    # an app admin never touches a platform admin
            why = rbac.TITLE["platform"]
            self.refused("/api/cad/devices", who, f"needs platform; {may}")
            return _json(403, {"error": why})
        try:
            return _json(200, devadmin.act(svc, body, who.email, admin))
        except PermissionError as e:
            return _json(403, {"error": str(e)})
        except ValueError as e:
            return _json(400, {"error": str(e)})

    def _alert_setups(self) -> dict | None:
        """Which phones have alerts set up, or None where the hub can't say (no push, off, or its file not readable)."""
        from sizeup.push import service as push
        service = push.installed()
        if service is None:
            return None
        try:
            return service.setups()
        except Exception as e:  # noqa: BLE001 - the list and Revoke don't wait on this
            self.cad.log(f"CAD: users: phones' alert state not read ({type(e).__name__})")
            return None

    def _platform_device(self, svc, did: str, actor: str) -> bool:
        """Is this another person's device, and they a platform admin?"""
        owner = next((d["email"] for d in svc.list_devices() if d["id"] == did), "")
        if not owner or owner == actor:
            return False
        p = self.cad.settings.known_person(owner)
        return bool(p and rbac.role_of(p["role"]) == "platform_admin")

    def _stations(self, who) -> tuple[int, bytes, str]:
        """GET /api/cad/stations: Settings > Station > Stations (sizeup/cloud/stations.py). The hub's only, and only for
        an admin with a verified sign-in (never without one: these are the station link's keys). Never a hash."""
        reg = getattr(self.cad, "stations", None)
        if reg is None:
            return _json(404, {"error": "stations are the hub's"})
        if (why := self._signed_admin(who)) is not None:
            return _json(403, {"error": why})
        out = reg.panel(getattr(self.cad, "stations_live", None))     # each station's row (#1069): online, build, health
        sw = getattr(self.cad, "stt_workers", None)          # each station's whisper in the STT pool (#639 phase 2)
        if sw is not None:
            on = sw.pool_settings().get("stations") or {}
            for s in out.get("stations", []):
                s["pool_whisper"] = bool(on.get(s["id"], False))
        return _json(200, out)

    def _tapout(self, who) -> tuple[int, bytes, str]:
        """GET /api/cad/tapout: Settings > Platform > Stations > Tapout (sizeup/cloud/tapout.py): its keys (never a hash)
        and what the device last said. The hub's only, and only for an admin with a verified sign-in."""
        reg = getattr(self.cad, "tapout", None)
        if reg is None:
            return _json(404, {"error": "Tapout posts to the hub"})
        if (why := self._signed_admin(who)) is not None:
            return _json(403, {"error": why})
        pa = getattr(self.cad, "prealert", None)
        return _json(200, dict(reg.panel(), device=pa.device_view() if pa is not None else None))

    def _stt_workers(self, who) -> tuple[int, bytes, str]:
        """GET /api/cad/stt-workers: Settings > Station > STT workers (sizeup/cloud/sttworkers.py, #639). The hub's only,
        and only for an admin with a verified sign-in. Never a hash."""
        reg = getattr(self.cad, "stt_workers", None)
        if reg is None:
            return _json(404, {"error": "speech-to-text workers are the hub's"})
        if (why := self._signed_admin(who)) is not None:
            return _json(403, {"error": why})
        out = reg.panel(getattr(self.cad, "stt_workers_live", None))
        sm = getattr(self.cad, "stt_models", None)
        if sm is not None:                                   # each channel's speech model (sizeup/sttmodels.py)
            out["models"] = self._models_panel()
            out["llm"] = sm.llm_panel()
        return _json(200, out)

    def _metrics(self, query: str, who) -> tuple[int, bytes, str]:
        """GET /api/cad/metrics: the station's signal metrics (sizeup/cloud/metricstore.py). The hub's only, and only for
        an admin with a verified sign-in, like Settings > Station > Stations: closed without one."""
        store = getattr(self.cad, "station_metrics", None)
        if store is None:
            return _json(404, {"error": "station metrics are the hub's"})
        if (why := self._signed_admin(who)) is not None:
            return _json(403, {"error": why})
        from sizeup.cloud.metricstore import MetricsError
        q = parse_qs(query)
        if "view" in q:                         # #606: suggestions, Health's sparks, the shifts (metricsinsight.py)
            ins = getattr(self.cad, "station_metrics_insight", None)
            if ins is None:
                return _json(404, {"error": "station metrics are the hub's"})
            try:
                return _json(200, ins.view(q["view"][0]))
            except ValueError as e:
                return _json(400, {"error": str(e)})
        try:
            return _json(200, store.query(q))
        except MetricsError as e:
            return _json(400, {"error": str(e)})

    def get(self, path: str, query: str, who=None) -> tuple[int, bytes, str]:
        with sourcekeys.request_context(who):       # another system's traffic: a signed-in person only (#419)
            return self._get(path, query, who)

    def _get(self, path: str, query: str, who=None) -> tuple[int, bytes, str]:
        if (no := self.read_refused(path, who)) is not None:
            return no
        try:
            if path in ("/api/cad/logs", "/api/cad/logs/status"):
                return self._logs(path, query, who)
            if path == "/api/cad/stations":
                return self._stations(who)
            if path == "/api/cad/stt-workers":
                return self._stt_workers(who)
            if path == "/api/cad/tapout":
                return self._tapout(who)
            if path == "/api/cad/devices" and getattr(self.cad, "devices", None) is not None:
                return self._devices(who)
            if path == "/api/cad/metrics":
                return self._metrics(query, who)
            if path == "/api/cad/datasources":
                return self._datasources(parse_qs(query), who)
            if path == "/api/cad/notify":
                return self._notify(who)
            if path == "/api/cad/responders" and getattr(getattr(self.cad, "responders", None), "consoled", False):
                return self._responders(self.cad.responders, query, who)
            if path == "/api/cad/area/checks" and getattr(getattr(self.cad, "responders", None), "shows_area", bool)():
                return self._area_checks(self.cad.responders, query, who)
            if path == "/api/cad/rigs/people" and getattr(self.cad, "follow", None) is not None:
                return self._rig_people(self.cad.follow, who)
            if path == "/api/cad/whoami":
                out = self.cad.settings.whoami(who.email if who is not None else "")
                if getattr(self.cad, "devices", None) is not None:      # the app's sign-in is on: its devices card
                    out["app_signin"] = True
                if getattr(self.cad, "follow", None) is not None:      # the maps ask who is on the way (#1405)
                    out["rig_people"] = True
                if self.cad.profiles and out["source"] == "access":
                    out["profile"] = True            # the profile menu's "My profile"
                    out["titles"] = self.cad.settings.my_titles(who.email)        # ... and its line (#1438)
                if getattr(getattr(self.cad, "responders", None), "consoled", False):   # responder status is on: the page asks for it
                    out["responders"] = True
                    if who is not None and who.email and (me := self.cad.settings.known_person(who.email)):
                        out["person"] = str(me["id"])                   # to find oneself in the state's notice_acks
                return _json(200, out)
            if path in ("/api/cad/activity", "/api/cad/export/activity.csv"):
                return self._activity(parse_qs(query), who, csv=path.endswith(".csv"))
            if path == "/api/cad/profile" and self.cad.profiles:
                if who is None or not who.email:
                    return _json(403, {"error": "Sign in"})
                return _json(200, self.cad.settings.my_profile(who.email))
            if path == "/api/cad/settings":
                out = self.cad.settings_get("users" if parse_qs(query).get("part") == ["users"] else None)
                mine = self._app_roles_of(who)
                if mine is not None:           # app roles (#1273): the admins see everyone's, anyone else their own
                    for o in out["operators"]:
                        if o["email"] != mine:
                            o.pop("app_role", None)
                    out.pop(driverlists.SECTION, None)         # driver lists (#1393): the admins' alone
                return _json(200, out)
            if path == "/api/cad/settings/export":
                return _json(200, self.cad.settings_export())
            if path == "/api/cad/settings/audit":
                out = self.cad.settings_audit_log(parse_qs(query), self._may(who))
                mine = self._app_roles_of(who)
                if mine is not None:
                    profiles.redact_app_roles(out["audit"], {o["name"] for o in self.cad.settings.operators()
                                                             if o["email"] == mine})
                    driverlists.redact_audit(out["audit"])
                return _json(200, out)
            if path == "/api/cad/stt":
                return _json(200, self.cad.settings.stt_page())
            if path == "/api/cad/streetview":
                return self._streetview()
            if path == "/api/cad/squelch":
                return _json(200, self.cad.settings.squelch_page())
            if path == "/api/cad/tones":
                return _json(200, self.cad.tone_names())
            if path == "/api/cad/state":
                return _json(200, self.cad.state())
            if path == "/api/cad/runcards":
                return _json(200, {"run_cards": self.cad.run_cards()})
            if path == "/api/cad/airport":
                return _json(200, airport.layer())
            if path == "/api/cad/history":
                return _json(200, self.cad.history())
            if path == "/api/cad/admin":
                return _json(200, self.cad.admin())
            if path == "/api/cad/radios":
                return _json(200, self.cad.radio_registry())
            if path == "/api/cad/comms":
                return _json(200, self.cad.comms_query(parse_qs(query)))
            if path == "/api/cad/comms/sources":
                return _json(200, self.cad.comms_sources(parse_qs(query)))
            if path == "/api/cad/radio-names":        # one name per source, every label on the page (sizeup/radionames.py)
                return _json(200, self.cad.radio_names())
            if m := INTEL_EXPORT.fullmatch(path):
                return self._intel_export(m.group(1), query, who)
            if (m := INTEL_NOTES.fullmatch(path)) or (mi := INCIDENT_INTEL.fullmatch(path)):    # notes: signed in
                if not sourcekeys.may_see_context(self.cad.comms.context_broadcast):
                    return _json(403, {"error": "radio pre-alerts need a sign-in (Cloudflare Access)"})
                n = self.cad.intel_admin.notes
                if m:
                    return _json(200, n.of_event(int(m.group(1)), who.email if who is not None else "", self._admin(who)))
                return _json(200, n.of_incident(int(mi.group(1))))
            if path in ("/api/cad/intel", "/api/cad/intel/events", "/api/cad/intel/list",
                        "/api/cad/intel/search", "/api/cad/intel/squawk-trail",
                        "/api/cad/intel/aircraft-trail"):                          # radio pre-alerts: signed in
                if not sourcekeys.may_see_context(self.cad.comms.context_broadcast):
                    return _json(403, {"error": "radio pre-alerts need a sign-in (Cloudflare Access)"})
                ia = self.cad.intel_admin
                if path == "/api/cad/intel/list":       # the Intel page (sizeup/intel/eventlog.py)
                    return _json(200, ia.listing(parse_qs(query), self._operator(who)))
                if path == "/api/cad/intel/search":     # Search's opt-in Intel events (#937)
                    return _json(200, ia.search(parse_qs(query)))
                if path == "/api/cad/intel/aircraft-trail":     # an airport event's aircraft: trail, live (airtrail.py)
                    eid = (parse_qs(query).get("id") or [""])[0][:10]
                    if eid[:1] == "-" and eid[1:].isascii() and eid[1:].isdigit():     # an airport alert's row (#1463)
                        return _json(200, self.cad.alert_aircraft.air_trail(int(eid[1:])))
                    return _json(200, self.cad.intel.air_trail(int(eid)) if eid.isascii() and eid.isdigit() else {"trails": []})
                if path == "/api/cad/intel/squawk-trail":   # a squawk event's aircraft trail, by its hex (aircraft.py)
                    ly = getattr(self.cad, "aircraft_layer", None)
                    eid = (parse_qs(query).get("id") or [""])[0][:9]
                    ev = self.cad.intel.events.get(int(eid)) if eid.isascii() and eid.isdigit() else None
                    hx = str((ev.aircraft or {}).get("hex") or "") if ev is not None and ev.category == "squawk" else ""
                    return _json(200, {"trails": ly.sos_trail(hx) if ly is not None and hx else []})
                return _json(200, ia.page() if path == "/api/cad/intel" else ia.events(parse_qs(query), self._admin(who)))
            if m := PREALERT_INFO.fullmatch(path):
                return self._prealert_info(m.group(1), int(m.group(2)), who)
            if path == "/api/cad/rigs":
                return _json(200, self.cad.rig_list())
            if path == "/api/cad/alarms":
                return _json(200, self.cad.alarms_page())
            if path in ("/api/cad/search", "/api/cad/search.csv"):
                return self._search(parse_qs(query), who, csv=path.endswith(".csv"))
            if m := BUILDING.fullmatch(path):
                return self._buildings_get(m.group(1), parse_qs(query), who)
            if path == "/api/cad/site":
                return _json(200, sitepage.read(self.cad, parse_qs(query)))
            if path == "/api/cad/premise":
                return _json(200, self.cad.premise.listing(parse_qs(query), self._may(who)))
            if path in ("/api/cad/preplan", "/api/cad/preplan/where", "/api/cad/preplan.csv"):
                return self._preplan(path, query, who)
            if path in ("/api/cad/stt/corrections", "/api/cad/stt/corrections.jsonl") or STT_CORRECTION.fullmatch(path):
                return self._stt_fix(path, query, who)
            if path.startswith("/api/cad/preplan/docs"):
                return self._docs_get(path, query, who)
            if path in ("/api/cad/hydrants", "/api/cad/hydrants.csv") or HYDRANT.fullmatch(path):
                return self._hydrants_get(path, query, who)
            if m := HERE.fullmatch(path):
                return _json(200, self.cad.addrs.here(int(m.group(1)), self._may(who)))
            if m := SUGGEST.fullmatch(path):
                return _json(200, {"units": self.cad.suggest_units(int(m.group(1)), (parse_qs(query).get("q") or [""])[0][:20])})
            if m := INCIDENT.fullmatch(path):
                if m.group(2) is None:
                    out = self.cad.full(int(m.group(1)))
                    att = getattr(self.cad, "attachments", None)
                    if att is not None and isinstance(out, dict):
                        out["attachments"] = att.list(int(m.group(1)))
                    return _json(200, out)
            if (m := INCIDENT_ATTACHMENTS.fullmatch(path)) or (m := ATTACHMENT.fullmatch(path)):
                return self._attachments_get(path, m, parse_qs(query), who)
            if m := EXPORT.fullmatch(path):
                data = self.cad.export(m.group(1))
                return (200, data, "text/csv; charset=utf-8") if data is not None else (404, b"no such export\n", "text/plain")
            if path == "/api/cad/tts/voices":
                return _json(200, self.cad.tts_voices())
            if path == "/api/cad/places":
                return _json(200, self.cad.search_places(parse_qs(query)))
            if path == "/api/cad/places/map":
                body, etag = self.cad.places_map()
                return 200, body, JSON, {"ETag": etag, "Cache-Control": "private, no-cache"}
            if path == "/api/cad/geocode":
                return _json(200, self.cad.geocode((parse_qs(query).get("q") or [""])[0]))
            if path == "/api/cad/geocode/here":
                return _json(200, self.cad.here(parse_qs(query)))
            if m := DISPATCH_WAV.fullmatch(path):
                wav = self.cad.dispatch_audio(int(m.group(1)))
                return (200, wav, "audio/wav") if wav else (404, b"no audio for that dispatch\n", "text/plain")
            if m := PREVIEW_WAV.fullmatch(path):
                wav = self.cad.preview_audio(m.group(1))
                return (200, wav, "audio/wav") if wav else (404, b"no such preview\n", "text/plain")
        except CadError as e:
            return _json(400, {"error": str(e)})
        return 404, b"not found\n", "text/plain"

    def post(self, path: str, raw: bytes, who=None, client: tuple[str, str] = NO_CLIENT) -> tuple[int, bytes, str]:
        with sourcekeys.request_context(who):
            return self._post(path, raw, who, client)

    def _post(self, path: str, raw: bytes, who=None, client: tuple[str, str] = NO_CLIENT) -> tuple[int, bytes, str]:
        try:
            body = json.loads(raw or b"{}")
        except ValueError as e:
            return _json(400, {"error": f"bad JSON: {e}"})
        if not isinstance(body, dict):
            return _json(400, {"error": "the body must be a JSON object"})
        c = self.cad
        signed = who is not None and bool(who.email)
        # "_..." is the server's own, never the page's: what the person may read (_may, premise notes #403), who wrote an
        # intel note (_email, notes.py), the app's site adds (_author, _key, _ctx, #1327)
        for k in [k for k in body if k.startswith("_")]:
            del body[k]
        if path in ("/api/cad/stations", "/api/cad/stt-workers", "/api/cad/tapout") and not signed:
            return _json(403, {"error": "Platform admins only: sign in"})     # a station's keys: never without a verified admin
        try:
            if signed:                             # signed in: that's the operator, not what the page typed
                st = c.settings.standing(who.email)
                if refused := self.permit(path, who, body, st, client):
                    return refused
                body["operator"] = st["operator"]
                if PREMISE.fullmatch(path) or PREPLAN.fullmatch(path) or DOCS.fullmatch(path):
                    body["_may"] = rbac.content_may(st["may"])
                if INTEL_NOTES.fullmatch(path) or INTEL_NOTE.fullmatch(path):     # a note's author, and an admin's say
                    body["_may"], body["_email"] = rbac.content_may(st["may"]), who.email
                if path == "/api/cad/devices" and getattr(self.cad, "devices", None) is not None:
                    return self._devices(who, body)      # its own role check, its own activity (#558)
            elif DOCS.fullmatch(path):
                body["_may"] = "dispatcher"            # all-in-one: an editor of site documents, never an admin (#459)
            if path == "/api/cad/profile" and c.profiles:
                if not signed:                     # whose it would be is the sign-in's, never the body's
                    return _json(403, {"error": "Sign in"})
                out = c.settings.set_my_company(who.email, body)
            elif (m := NOTICE_ACK.fullmatch(path)) and getattr(c, "responders", None) is not None:
                if not signed:                     # the sign-in's own person, never one the body names
                    return _json(403, {"error": "Sign in"})
                from sizeup.api.v1.responding import ResponderError
                try:
                    out = c.responders.console_acknowledge(who.email, int(m.group(1)))
                except ResponderError as e:
                    return _json(e.status, {"error": str(e)})
            else:
                out = self._write(path, body, signed, st["may"] if signed else None)
        except TierRefused as e:               # the write itself refused it (defence in depth, Settings.post / _users_op)
            if signed:
                self.refused(path, who, f"needs {e.need}; {e.role}", client)
            return _json(403, {"error": str(e)})
        except LastAdmin as e:
            if signed:
                self.refused(path, who, "the last platform admin", client)
            return _json(409, {"error": str(e)})
        except NoteForbidden as e:             # an intel note not this person's (sizeup/intel/notes.py): refused, logged
            if signed:
                self.refused(path, who, str(e), client)
            return _json(403, {"error": str(e)})
        except AliasNeedsConfirm as e:         # an alias that would place a few of the week's transmissions: asked
            return _json(409, {"error": str(e), "confirm": True, "count": e.count})
        except PlaceNameTaken as e:            # an alias that is another place's name already (settings.py)
            return _json(409, {"error": str(e)})
        except TooSoon as e:                   # a data source's Refresh now, refused (#186): rate limit, running, resting
            if signed:
                self.refused(path, who, str(e), client)
            return _json(429, {"error": str(e)})
        except (BuildingAssign, BuildingHides) as e:     # the admin has to say more (the body says what)
            return _json(400, e.body())
        except NoteConflict as e:              # an item changed since the editor read it; a note's answer says to what
            note = getattr(e, "note", None)
            return _json(400, {"error": str(e)} | ({"note": note} if note else {}))
        except BuildingConflict as e:          # a building changed under the editor (#1181): look again
            return _json(409, e.body())
        except CadError as e:
            return _json(400, {"error": str(e)})
        if out is None:
            return 404, b"not found\n", "text/plain"
        self.did(path, who, body, out, client)
        return _json(200, out)

    def _write(self, path: str, body: dict, guard: bool, actor: str | None = None):
        """The write itself: its answer, None for no such route. guard: roles enforced: keep a platform admin. actor:
        who is asking (their role; None: not enforced), checked again where Settings changes."""
        c = self.cad
        if m := SETTINGS.fullmatch(path):
            return c.settings_post(m.group(1), body, guard=guard, actor=actor)
        if path == "/api/cad/stations" and body.get("action") == "pool_whisper" and getattr(c, "stt_workers", None):
            from sizeup.cloud.sttworkers import WorkerError
            op = str(body.get("operator") or "")
            sid, on = str(body.get("id") or ""), body.get("on")
            if not sid or not isinstance(on, bool) or c.stations.row(sid) is None:
                raise CadError("pool_whisper: {id: a station, on: true or false}")
            try:     # this station's whisper in the STT pool (#639 phase 2): audited like the pool's switches
                return c.stt_workers.act({"action": "pool", "stations": {sid: on}}, op,
                                         lambda k, old, new: c.settings.note(op, "system", k, old, new))
            except WorkerError as e:
                raise CadError(str(e)) from None
        if path == "/api/cad/stations" and getattr(c, "stations", None) is not None:
            from sizeup.cloud.stations import StationError
            op = str(body.get("operator") or "")
            try:     # in the Settings audit (System): what was done to which station, never a token
                return c.stations.act(body, op, lambda k, old, new: c.settings.note(op, "system", k, old, new))
            except StationError as e:
                raise CadError(str(e)) from None
        if path == "/api/cad/stt-workers" and body.get("action") == "channel_model" \
                and getattr(c, "stt_models", None) is not None:
            op = str(body.get("operator") or "")
            key = str(body.get("key") or "")
            hook = getattr(c, "stt_champion_change", None)

            def before(k: str, was: dict, now: dict) -> None:     # (a champion change: intel told before it applies)
                if hook is not None and was.get("model") != now.get("model"):
                    hook(k, was.get("model") or "", now.get("model") or "", op, "settings")
            try:     # a channel's speech model, context, call signs and challenger, in the Settings audit (Radios)
                old, new = c.stt_models.set(key, {k: body[k] for k in ("model", "context", "callsigns", "challenger",
                                                                       "pct", "shadow") if k in body}, before=before)
            except ValueError as e:
                raise CadError(str(e)) from None
            self._models_audit(op, key, old, new)
            return {"ok": True, "key": key, "channel": new, "models": self._models_panel()}
        if path == "/api/cad/stt-workers" and body.get("action") == "promote" \
                and getattr(c, "stt_promote", None) is not None:
            op = str(body.get("operator") or "")
            key = str(body.get("key") or "")
            try:     # an admin's promote: only on evidence, shown first (#869); intel told before it applies
                got = c.stt_promote(key, op, confirm=body.get("confirm") is True)
            except ValueError as e:
                raise CadError(str(e)) from None
            if "confirm" in got:
                return {"ok": True, "key": key, "confirm": got["confirm"]}
            self._models_audit(op, c.stt_models.key_of(key), got["old"], got["new"])
            return {"ok": True, "key": key, "evidence": got["evidence"], "models": self._models_panel()}
        if path == "/api/cad/stt-workers" and body.get("action") == "llm_model" \
                and getattr(c, "stt_models", None) is not None:
            op = str(body.get("operator") or "")
            try:     # the workers' local LLM and its VRAM priority (sizeup/sttmodels.py), in the Settings audit (System)
                old, new = c.stt_models.set_llm(body.get("model"), body.get("priority"))
            except ValueError as e:
                raise CadError(str(e)) from None
            for f in ("model", "priority"):
                if old.get(f) != new.get(f):
                    c.settings.note(op, "system", f"stt workers/llm/{f}", old.get(f) or "worker.toml",
                                    new.get(f) or "worker.toml")
            return {"ok": True, "llm": c.stt_models.llm_panel()}
        if path == "/api/cad/stt-workers" and getattr(c, "stt_workers", None) is not None:
            from sizeup.cloud.sttworkers import WorkerError
            op = str(body.get("operator") or "")
            pool = getattr(c, "stt_pool_forget", None)
            try:     # in the Settings audit (System): what was done to which worker, never a token
                return c.stt_workers.act(body, op, lambda k, old, new: c.settings.note(op, "system", k, old, new),
                                         on_revoke=pool)
            except WorkerError as e:
                raise CadError(str(e)) from None
        if path == "/api/cad/tapout" and getattr(c, "tapout", None) is not None:
            from sizeup.cloud.tapout import TapoutError
            op = str(body.get("operator") or "")
            try:     # in the Settings audit (System): what was done to which key, never a token
                return c.tapout.act(body, op, lambda k, old, new: c.settings.note(op, "system", k, old, new))
            except TapoutError as e:
                raise CadError(str(e)) from None
        if path == "/api/cad/incident":
            return c.create(body)
        if m := INCIDENT_CHANNEL.fullmatch(path):
            return c.incident_channel(int(m.group(1)), body)
        if m := NOTIF_KIND.fullmatch(path):
            return c.notif.set_kind(int(m.group(1)), body)
        if m := STILL_OFF.fullmatch(path):
            return c.notices.answer(int(m.group(1)), body)
        if m := NOTIF_HYD.fullmatch(path):
            return c.notif.hydrants_op(int(m.group(1)), body)
        if m := INCIDENT.fullmatch(path):
            iid, action = int(m.group(1)), m.group(2)
            fn = {None: c.update, "accept": c.accept, "dismiss": c.dismiss, "close": c.close, "reopen": c.reopen, "note": c.note,
                  "recommend": c.recommend, "preview": c.preview, "dispatch": c.dispatch, "upgrade": c.upgrade,
                  "attach": c.attach, "link": c.link_traffic, "unlink": c.unlink_traffic, "keep": c.keep_traffic,
                  "return": c.return_unit, "feed-use": c.feed_use, "auto-undo": c.auto_undo, "ma-return": c.ma_return,
                  "radio-responding": c.radio_responding,
                  "merge": c.merge,
                  "separate": lambda i, b: c.sources.separate_page(i, str(b.get("operator") or "")[:320])}[action]
            return fn(iid, body)
        if m := UNIT.fullmatch(path):
            return c.unit_status(int(m.group(1)), body)
        if path == "/api/cad/dispatch-mode":
            return c.dispatch_mode(body)
        if path == "/api/cad/streetview/open":
            return c.streetview_open(body)
        if m := PREALERT.fullmatch(path):
            return c.prealert_dismiss(int(m.group(1)), body)
        if m := AIRPORT_AIRCRAFT.fullmatch(path):
            return c.alert_aircraft.pick(int(m.group(1)), body)
        if m := AIRPORT_ALERT.fullmatch(path):
            return c.airport_alert(int(m.group(1)), m.group(2), body)
        if m := HINT.fullmatch(path):
            return c.hint(int(m.group(1)), m.group(2), body)
        if m := OOS_NOTICE.fullmatch(path):
            return c.oos_notice(int(m.group(1)), m.group(2), body)
        if (m := INTEL_NOTES.fullmatch(path)) or (mn := INTEL_NOTE.fullmatch(path)):
            if not sourcekeys.may_see_context(c.comms.context_broadcast):
                raise CadError("radio pre-alerts need a sign-in (Cloudflare Access)")
            n = c.intel_admin.notes
            if m:
                return n.add(int(m.group(1)), body)
            return {"/done": n.done, "/alias": n.alias}.get(mn.group(2) or "", n.edit)(int(mn.group(1)), body)
        if m := INTEL_AIRCRAFT.fullmatch(path):
            if not sourcekeys.may_see_context(c.comms.context_broadcast):
                raise CadError("radio pre-alerts need a sign-in (Cloudflare Access)")
            return c.intel_admin.pick_aircraft(int(m.group(1)), body)
        if m := INTEL_EVENT.fullmatch(path):
            if not sourcekeys.may_see_context(c.comms.context_broadcast):
                raise CadError("radio pre-alerts need a sign-in (Cloudflare Access)")
            ia = c.intel_admin
            return (ia.dismiss if m.group(2) == "dismiss" else ia.feedback)(int(m.group(1)), body)
        if m := ALARM_ACK.fullmatch(path):
            return c.alarm_ack(int(m.group(1)), body)
        if m := POSSIBLE_DISMISS.fullmatch(path):
            return c.possible_dismiss(int(m.group(1)), body)
        if m := ALARM_CLEAR.fullmatch(path):
            return c.alarm_clear(int(m.group(1)), body)
        if REMINDER_ACK.fullmatch(path):
            return c.reminders.ack(body)
        if m := UNIT_STATION.fullmatch(path):
            return c.unit_station(int(m.group(1)), body)
        if path == "/api/cad/runcards":
            return c.save_run_card(body)
        if path == "/api/cad/runcards/delete":
            return c.delete_run_card(body)
        if path == "/api/cad/radios":
            return c.save_radio(body)
        if path == "/api/cad/radios/delete":
            return c.delete_radio(body)
        if path == "/api/cad/radios/range":
            return c.save_radio_range(body)
        if path == "/api/cad/radios/range/delete":
            return c.delete_radio_range(body)
        if path == "/api/cad/radio-id":
            return c.name_radio(body)
        if path == "/api/cad/outside-units":
            return c.outside.edit(body)
        if m := PREMISE.fullmatch(path):
            if m.group(1) is None:
                return c.premise.create(body)
            return (c.premise.ack if m.group(2) else c.premise.edit)(int(m.group(1)), body)
        if m := BUILDINGS.fullmatch(path):
            return c.own_buildings.act(m.group(1), body)
        if m := PREPLAN.fullmatch(path):
            return c.preplan.create(body) if m.group(1) is None else c.preplan.edit(int(m.group(1)), body)
        if m := STT_CORRECTION.fullmatch(path):
            return c.stt_fix.save(m.group(1), body)
        if m := HYDRANT.fullmatch(path):
            if m.group(1) is None:
                return c.hydrants.create(body)
            if m.group(1) == "import":
                return c.hydrants.import_csv(body)
            if m.group(1) == "search":
                raise CadError("search: GET")
            return c.hydrants.edit(m.group(1), body)
        if m := DOCS.fullmatch(path):
            if m.group(1) is None:
                raise CadError("upload: the file as the body, its details in X-Sizeup-Doc")
            return c.preplan_docs.edit(int(m.group(1)), body)
        if m := DATASOURCE.fullmatch(path):
            return self._ds_refresh(unquote(m.group(1)), body)
        if m := DVR_PIN.fullmatch(path):
            return self._dvr_pin(m.group(1), body)
        if m := DVR_CLIP.fullmatch(path):
            return {"ok": True, "attachment": self._attach_call(lambda a: a.save_camera(m.group(1), body,
                                                                                         str(body.get("operator") or "")))}
        if m := INCIDENT_AUDIO_DELETE.fullmatch(path):
            return {"ok": True, **self._attach_call(
                lambda a: a.delete_audio(int(m.group(1)), str(body.get("operator") or "")))}
        if (m := ATTACHMENT.fullmatch(path)) and m.group(2) == "delete":
            return {"ok": True, "attachment": self._attach_call(lambda a: a.delete(m.group(1), str(body.get("operator") or "")))}
        return None

    # -- incident attachments (#323, sizeup/attachments.py) -----------------------------------------------------------

    def _attach_call(self, fn):
        from sizeup.attachments import NOT_CONFIGURED, AttachError
        from sizeup.aws import AwsError
        att = getattr(self.cad, "attachments", None)
        if att is None:
            raise CadError(NOT_CONFIGURED)
        try:
            return fn(att)
        except AttachError as e:
            raise CadError(str(e)) from None
        except AwsError as e:
            raise CadError(f"S3: {e}") from None

    def _attachments_get(self, path: str, m, q: dict, who):
        """The attachments' GETs: anyone signed in; a view, a download and an export are audited (and in the person's
        activity)."""
        from sizeup.attachments import NOT_CONFIGURED, AttachError
        from sizeup.aws import AwsError
        att = getattr(self.cad, "attachments", None)
        email = who.email if who is not None and who.email else ""
        name = email
        if email:
            try:
                name = self.cad.settings.standing(email)["operator"] or email
            except CadError:
                pass
        hdr = {"Cache-Control": "no-store"}

        def note(summary: str, iid) -> None:
            if email:
                self.cad.activity.record(email, "action", f"GET {path}", summary, _number(self.cad, iid))
        try:
            if m.re is INCIDENT_ATTACHMENTS:
                iid, what = int(m.group(1)), m.group(2)
                if att is None:
                    if what == "attachments":
                        return _json(200, {"configured": False, "attachments": []})
                    return _json(400, {"error": NOT_CONFIGURED})
                if what == "attachments":
                    return _json(200, {"configured": att.configured,
                                       "attachments": att.list(iid, deleted=(q.get("deleted") or [""])[0] == "1")})
                if what == "attachments/audit":
                    return _json(200, {"audit": att.audit_rows(iid=iid)})
                body, fname = att.export(iid, name)
                note(f"Exported the attachments of {_number(self.cad, iid) or f'event {iid}'}", iid)
                return 200, body, "application/zip", {"Content-Disposition": f'attachment; filename="{fname}"', **hdr}
            if att is None:
                return _json(400, {"error": NOT_CONFIGURED})
            aid, what = m.group(1), m.group(2)
            row = att.row(aid)
            if row is None:
                return _json(404, {"error": "no such attachment"})
            if what is None:
                return _json(200, {"attachment": att.public(row), "audit": att.audit_rows(aid=aid, limit=100)})
            if what == "delete":
                return 405, b'{"error":"POST"}', JSON
            if what == "index.m3u8":
                body = att.playlist(aid)
                att.viewed(row, name)
                return 200, body, "application/vnd.apple.mpegurl", hdr
            if what == "audio.wav":
                body = att.audio_wav(aid)
                att.viewed(row, name)
                return 200, body, "audio/wav", {"Cache-Control": "private, max-age=3600"}
            if what == "download":
                body, fname, ctype = att.download(aid)
                att.viewed(row, name, "download")
                note(f"Downloaded the {row['kind']} attachment {aid}", row["incident_id"])
                return 200, body, ctype, {"Content-Disposition": f'attachment; filename="{fname}"', **hdr}
            return 200, att.segment(aid, int(m.group(3))), "video/MP2T", {"Cache-Control": "private, max-age=3600"}
        except KeyError:
            return _json(404, {"error": "not stored (saving, failed or deleted)"})
        except AttachError as e:
            return _json(400, {"error": str(e)})
        except AwsError as e:
            return _json(502, {"error": f"S3: {e}"})
