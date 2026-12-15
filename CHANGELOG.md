# SKULLPT — Changelog

## v1.22 - 2026-12-15 - Settings and Brush

The swarm settings and clay strokes have a native window now, instead
of living in the Description File only. **Settings and Brush** opens
from the icon rail or the Windows menu, one compartment at a time:
Brush, Cameras, Lighting (lights, then room and lamps), Animation,
Bones, Wiring (surface, geometry nodes, rules, drivers), Parts (UVs,
modifiers, shape keys, particles, physics), and Finish (glare,
denoise, color). Every setting the build really reads has a plain
control, and no control is decorative: camera lens, focus, clip,
shift and turntable; light kind, place, aim, strength, color, shadow,
size, angle and edge; exposure, sun, room, fog, lamp bulbs together
and one lamp on its own; timeline and keyframed moments; bones with
parents and whole parts; the noise to roughness chain; geometry
subdivide or transform; constraints and drivers; unwraps, modifiers,
shape keys, particles, and rigid bodies. Items can be added, edited,
and removed. A blank field means the setting is not written.

The Brush tab bends the clay live: pick a part and pull, push, carve,
crease, smooth, or detail, turn painting on, and click or drag on the
clay. The brush starts sized to the part, reach about 15% of its
middle size, and a ring under the mouse shows the real reach. A drag
lays one stroke each half reach; a crease goes from press to release
and presses in while you drag it. The editor builds the same
subdivided clay Blender makes (`skullpt/clay_mesh.py`, measured
against real Blender to about a micron at clay fineness 2, 3, and 4)
and bends it with the one shared sculpt implementation the Blender
workers run, so the bend on screen is the bend the build makes, not
an approximation of it. Every sculpted part bends, repeat and mirror
copies included, and only the chosen stroke keeps a thin marker.
Strokes can be listed, edited by number, and removed, clay fineness
is set per part, and an edit, a removal, or an undo bends the clay
again to match; a stroke left invalid mid-edit is skipped, never
half-applied. The plain limits: clicks land on the part's original
unbent surface, the same surface the build measures every stroke
against, so a big bend does not move where the next stroke lands; and
an imported mesh gets no live clay, because its shape is a mesh file,
not clay SKULLPT built.

Saving validates the whole description first and says what is wrong
in the window's own words, snapshots the old copy beside the job,
writes atomically, keeps unknown and untouched fields exactly, and
sends an approved job back through approval so stage work that no
longer matches says it needs a rebuild. Undo walks changes back
before saving. Nothing is selected when the window opens. The honest
limits stay the same: object animation channels, whole parts to
bones, noise to roughness, subdivide or transform geometry nodes, and
glare and denoise.

## v1.21 - 2026-12-15 - Smooth live clay

The clay bends live now. Finished sculpt strokes land as the exact
deltas the Blender workers measured, so Live work deforms the real
clay incrementally while duplicate sculptors work in different
places. Active strokes are never shown as finished, and there is
no fake animation between results.

Clay is smooth, not blocky facets: smooth vertex normals with a
crease rule per shape, finer round forms, clay lighting, and real
Catmull-Clark subdivision for round sculpt clay in Blender. Boxes
and mechanical forms keep crisp edges, shards stay faceted.

Worker pills are short and clean: one or two plain words (Pull,
Lighting, Camera), placed clear of each other, full job detail in
Activity. Labels can still be turned off while arrows stay.

## v1.20 - 2026-12-15 - Statue stages, clay sculpting, and the swarm

### One coordinator, setting coordinators, workers

Statue stage builds are run by one main coordinator. Under it, each
setting that has real work has its own coordinator, and that
coordinator makes only the workers this model needs: form, detail,
effects, presentation, sculpting, bevel and edges, modifiers, cuts
and booleans, UVs, color, materials, textures and surface, shader
wiring, geometry nodes, lighting, cameras, animation, rigging,
constraints, drivers, shape keys, physics and simulation, particles,
compositing, color management, imported mesh, collision, assembly,
measure, LOD, model export, rendering and output, machine checks,
the game-ready gate, critic, and Library. Every Blender domain
SKULLPT can drive has its lead in one registry, and every lead can
make more workers for any job that needs them. A lead with no work
in a job makes no worker and stays one quiet line in Activity.
A small job gets a small swarm. A big detailed job gets a bigger one.
There are no fixed worker counts and no three-worker ceiling.

Parts are split into nearby places, so duplicate workers do the same
job in different spaces at the same time. Each Blender worker is its
own process with its own folder, script, scene or delta file, stats,
and manifest. The main coordinator keeps the order and the memory:
workers start when the scenes they load are ready and their memory
reservation fits the RAM measured on this PC, and the rest wait
instead of swapping an 8 GB machine. A failed worker is retried
once, independent workers keep their work, cancel stops running and
queued workers, and assembly always merges in plan order. Renders
are one worker per camera. Physics, machine checks, and the
game-ready gate are small separate processes. The critic and Library
filing are named host lanes because one may hold a live seat and the
other moves the job's own state.

Live work shows only real backend events. A coloured arrow marks a
real active worker at its real place, with a small pill saying one or
two plain words (Pull, Lighting, Camera) placed clear of the other
pills; the part and whole job stay in Activity, and Hide worker
labels turns the pills off while the arrows stay. Activity shows the main
coordinator, each setting coordinator, and its workers in plain
words. You can orbit, pan, and zoom while work runs, and reopening
shows the same recorded state.

Clay looks like clay. The viewport shades smooth vertex normals
with a crease rule per shape instead of one flat value per triangle,
round forms are tessellated finer, and the lighting is a clay
matcap's warm key, cool fill, and rim that stays with the camera
while orbiting, with anti-aliasing on. In Blender, round sculpt
clay is a real Catmull-Clark surface scaled back to the authored
size, not flat facets split into smaller flat facets; boxes and
other mechanical forms keep crisp edges, and shards stay faceted
on purpose. The live preview still draws the worker's exact
vertices - only the shading changed.

### Cameras, lighting, animation, rigging, wiring, and the rest

Cameras are whole cameras now: position and target, `lens_mm`,
focus by distance or target with `aperture_fstop`, clip start and
end, shift, and `turntable_views` for evenly spaced views around
the target. One worker places each camera or view, and one render
worker renders each. Old cameras keep their exact meaning.

A `lighting` block says the scene's light in plain terms:
`exposure` in stops, `world` colour and strength, real `fog`, and
`lights` with a name, role (key, fill, rim, practical, or any plain
word), type (sun, point, spot, area), place, target or rotation,
energy, colour, shadow, and size or angle. Lamp parts take their
own `light` settings or the `glow` defaults, and the old fixed 60 W
lamp that blew renders out is now 8 W unless the job says otherwise.
One worker per light, plus an environment worker when world, fog,
or exposure is written. Lighting rides through every statue stage,
and Presentation keeps his own cameras first, then the standard
views.

A `blender` block carries the other domains: `animation` (timeline
and keyframed object channels, one worker per channel), `rigging`
(an armature, one worker per bone, whole parts weighted to bones),
`wiring` (shader node chains, geometry node groups, Blender
constraints, drivers), `uvs`, `modifiers`, `shape_keys`,
`particles`, `rigid_bodies`, `compositing` (glare and denoise), and
`color_management`. These need the built objects, so each duplicate
worker loads the assembled scene, applies only its slice in Blender,
and writes what Blender read back; one apply worker then applies
every record in plan order, because world and scene settings cannot
be appended like objects. A sequential build applies the same items
with the same functions in the same order.

Honest limits: real basic operations, not the whole of Blender.
Animation is object channels with no pose-bone tracks yet, weights
are whole parts to bones with no painted falloff, shader wiring is
a noise to roughness chain, geometry nodes subdivide or transform,
compositing is glare and denoise, and settings are written in the
Description File; there is no editor window for them yet.

### Real clay tools

A part may carry `sculpt` brush strokes in scene centimetres: pull,
push, carve, crease, smooth, and detail, with `sculpt_resolution`
for how much clay there is to move. Sculpting subdivides the part
and moves real mesh vertices. Duplicate sculpt workers take
different tools and places of one body at the same time; each writes
only its own vertex deltas, and one merge worker applies them in
description order, so two workers never write one mesh. Each worker
also lands the exact subdivided clay it measured and one file per
finished stroke before reporting that stroke done, so Live work
bends the real clay incrementally as duplicate sculptors finish in
different places. Active strokes are not shown as finished, and
the window never recomputes a brush or animates between results.
Reopening rebuilds the same clay from the attempt record. A job with
no sculpt settings is never given invented sculpting. These are
real deformation tools, not a promise of video-level artistry, and
there is no brush window yet: strokes are written in the
Description File.

### Statue stages

Scene jobs can use a five-stage statue pipeline: clay Anatomy, clay
Detail, clay Effects, real-material Color, and Presentation on a
display base. The native Statue Stages window has Stages and Part
stages tabs, one open stage, a saved snapshot for every attempt,
keep or redo before the next stage unlocks, background Blender work
with progress and cancel, and Library filing with front, side, back,
and close-up renders. Redo and description changes preserve old
attempts and mark dependent work stale.

Descriptions gain backward-compatible `statue_stages` and part
`stage` fields; unmarked parts are anatomy. Real `shard` and `swirl`
geometry is shared by Blender, the viewport preview, and triangle
estimates. Imported and cloud meshes are refused plainly because one
mesh cannot yet be split into anatomy, detail, and effects.

### Settings tabs

Settings is compartmentalized into Engines, Keys, Render, and
Workspace tabs instead of one long scroll. Engines keeps the status
rows and Setup check; Keys keeps the Gemini key, Groq key, and
Hugging Face token together; Render keeps the workspace render
defaults with the critic build check; Workspace keeps the folder
choice with backup. The controls, validation, saves, status
messages, worker threads, and routes are the same. Each tab has a
contained scroll safety net for a smaller saved window.

The same sweep found one other genuine stacked-scroll case: the
Render window side panel. It now has Parts, Renders, and Settings
tabs, with the viewport always visible and the same part editor,
render thumbnails, job render settings, and bake action. Natural
lists and single-topic forms were left alone.

### P2-14 parts physics

Parts can now carry their real physical properties, so a model
stops being just a shape: an optional `physics` block on any part
names its material class (a density table: steel, cast iron,
aluminium, glass, carbon fibre, rubber, plastic, magnesium and
more, kg/m^3), whether it is solid or a shell with a wall
thickness, an optional measured density or mass override, and a
`mount` declaring which part it assembles onto. Validation
refuses unknown material classes, bad walls, mounts to parts
that do not exist, and mount cycles. At build time the exporter
measures every mesh (signed volume, surface area, centroid), a
physics stage computes each part's mass - volume x density for
solids, area x wall x density for sheet parts - writes mass,
centroid and material class into the exported GLB as node extras
any consumer can read without SKULLPT, and reports the whole
assembly: total mass, centre of gravity, and the front/rear
axle split read off the wheel parts. Parts without a block
export exactly as before and are listed as having no physics
data; the game-ready gate verifies the extras landed and can
check the assembly against a declared expected mass. Applied
to a copy of the Mustang V4 job: all 107 nodes carry physics -
the dry modelled assembly totals 1,393.5 kg at a 53.6/46.4
split with a 0.529 m CG height, against the real S650 GT's
1,690 kg curb and ~54/46; the gap is the content the V4 model
does not carry (battery, rear seat, HVAC, harness, fluids,
accessories), accounted for in the job's report.

## v1.19 - 2026-11-30 - Car-body shapes (C1-C5)

Ordered by Joshua 2026-11-30: "Grow SKULLPT: add car-body shapes
to it, then rebuild the Mustang there." The order came out of the
v2 Mustang body job (mustang-gt-s650-body-v2-skullpt): the shape
vocabulary was boxes and full ellipsoids only, so the haunches
rendered as eggs stuck on the flanks and the glasshouse as an egg
under a floating roof slab. The missing pieces were named from
that failure, and this round adds exactly them - geometry
vocabulary, no new window, no new chrome.

- C1: profile extrusion. A new part shape, `profile`: profile_cm
  is a list of [x, z] points - the SIDE silhouette, x along the
  part, z up - swept along the part's width (size_cm is
  [x span, width, z span]; position_cm is the min corner in x/z
  and the near face in y). An optional `taper: [near, far]`
  scales the far ring's points around the profile centroid, so a
  greenhouse can narrow and a haunch can swell. Winding is
  normalised from the signed area, so a silhouette written in
  either direction builds with outward normals. This is the
  car-body op: body sides, greenhouses and fender shapes are all
  one profile each.
- C2: boolean subtract. Any part may carry `subtract`: a list of
  cutters (box by min corner + size_cm, cylinder by centre +
  radius_cm/depth_cm/axis, profile by min corner + profile_cm
  swept width_cm along Y), positioned in scene cm and cut out of
  the part with Blender's EXACT boolean, applied during the build
  so the GLB carries the real openings. Wheel arches are one
  cylinder cutter per arch straight through the body; a grille
  mouth is a box or profile cutter. Cutters are never rendered
  or exported. Repeat and mirror move a part's cutters with it
  (C5).
- C3: bevel on every shape. bevel_cm used to reach only box and
  extrude parts; written on a cylinder, lathe, tube, profile or
  wedge part it was silently dropped and the part kept its razor
  edges. It now applies to every shape (an explicit bevel still
  replaces the default softening; 0 still means sharp).
- C4: wedge. A triangular-prism part shape from size_cm alone -
  the high edge stands at +X, `flip_x` puts it at -X. Splitters,
  spoiler blades, hood power domes. Built as a 3-point profile
  extrusion, so it shares C1's winding and UV rules.
- C5: the supporting cast stays honest. The triangle estimates
  count the new shapes (profile 4n-4, wedge 8; cutters are not
  counted - a cut removes material and adds only a ring of faces
  around the opening, so like bevels the estimate stays a lower
  bound and the game-ready gate enforces the exact post-build
  count). The Live Render Window preview draws profiles and
  wedges too, taper included. A hemisphere/dome shape was
  considered and skipped: lathe already turns one from an arc
  profile, and a scaled sphere half-buried does the rest - no new
  vocabulary for what the old vocabulary already says.

Tests: tests/test_v29.py - validation for the new fields, the
estimates, expansion (cutters ride repeat/mirror, profile
silhouettes flip on x mirrors, wedge flips toggle), payload and
script tokens, viewport preview geometry, and a real-Blender
cycle that builds a profile body, cuts an arch through it, and
proves the cut from the build stats (the cut body carries the
hole's inner wall; the uncut body is exactly its estimate).

## v1.18 - 2026-11-21 - The Blender add-on manager (F1-F6)

Also in this version, a fix found 2026-11-26 before v1.18 shipped:
the Settings key check refused every Groq key as "not valid",
including brand-new ones. Proven against the real Groq API: the
check named no user agent, Groq's edge answers the default Python
user agent with HTTP 403 (error 1010) before the key is judged,
and the check read any 403 as an invalid key. The checks now name
a user agent (as the update checks already did), a 403 is reported
as the service refusing the check - never as the key being wrong -
and the live seat calls name a user agent too, since they would
have hit the same refusal.

Ordered by Joshua 2026-11-21: "Have it add a way to easily
install and manage blender add-ons." The design is
SKULLPT-addon-manager-design-2026-11-21.md. One new window and
one new backend module; Blender itself does the add-on work
through the same headless-script path the builds use, so nothing
about folder locations or zip layouts is guessed.

- F1: the list. A new backend module (skullpt/addons.py) runs
  one headless Blender query that returns the user-installed
  add-ons: module, name, version, author, description, and
  whether each is switched on. Blender is asked where its own
  user add-ons folder is (bpy.utils.user_resource), so a
  portable Blender (Joshua's 5.3.0) and a system Blender are
  the same code path. Only user-installed add-ons are listed;
  the ones that ship inside Blender are not SKULLPT's to
  manage. The query runs without --factory-startup, unlike the
  build runs: the manager must see the user's real preferences.
- F2: install and update. A picked .zip or .py goes through
  Blender's own addon_install, the new add-on is switched on,
  and preferences are saved, so it is still on next time
  Blender opens. Installing over an existing add-on is the
  update path. The installed module is found the way Blender
  finds it: the add-on list from before the install against
  the list after.
- F3: switch and remove. On and off are Blender's own
  addon_enable and addon_disable, preferences saved each
  time. Remove disables, then calls Blender's addon_remove,
  then proves the files are gone; if a Blender lacks the
  remove command, or the files survive it, the add-on's own
  files are deleted directly, and a fresh list query proves
  the module is gone before the window says "removed".
  (Found while building: Blender 4.5.9's addon_remove deletes
  the files and then trips over a window redraw that does not
  exist in a headless run. The error is caught; the file check
  is the verdict.)
- F4: the window. A Blender Add-ons window in the Windows
  menu: an Install add-on... button, one card per add-on
  (name, version, author, one-line description, an On tick,
  Update..., Remove with one plain confirmation), and a
  status line that says what just happened. Every Blender
  call runs on a worker thread. The empty state and the
  no-Blender state (with a button to the Setup check) are
  plain words, never dead controls.
- F5: the edges in plain words. The package checks that need
  no Blender run first, in pure Python: a zip holding a
  blender_manifest.toml is an extension package and is named
  as one (this version installs classic add-ons; extension
  support is a later addition); a zip packaged with its
  files at the top level, a zip with no add-on in it, and a
  file that is not a .zip or .py are each refused with the
  reason, before anything changes. An add-on that installs
  but cannot be switched on is taken back out when it was
  new, so a failed install changes nothing. The trust note
  (switching an add-on on runs its code, like in Blender
  itself; only install add-ons from places you trust) sits
  in the window and in Help.
- F6: proof and paperwork. tests/test_v28.py: backend unit
  tests at the faked Blender-runner seam, window tests at the
  faked backend seam, and a real-Blender cycle in a
  throwaway config (install, listed, off, on, updated
  1.0.0 to 2.0.0, removed, files gone) that runs wherever a
  Blender is found and skips where none is. Help gains a
  Blender add-ons section; README and DESIGN updated (the
  Bench is ten windows now).

## v1.17 - 2026-11-19 - The third user-audit fix round (E1-E4)

The 2026-11-19 hands-on user audit of v1.16 (0 P0, 0 P1, 4 P2)
worked as E1-E4. The audit report is
SKULLPT-user-audit-2026-11-19.md; the task list is
SKULLPT-task-list-2026-11-19-2.md. All 14 D-fixes from the last
round were verified holding as a user; this round is the four
small things the audit found in the fixed app.

- E1: an update restart reopens the workspace you were in. The
  updater relaunched with plain run.sh and no workspace, so the
  Bench came back on the default workspace and the "Updated to
  vX" note was posted in that workspace's chat. The workspace in
  use is now carried through the whole hand-off: the Bench
  records it in the staged update when the update is pulled,
  passes it to the updater on both the restart-now hand-off and
  the deferred startup hand-off (the launching Bench's own
  workspace wins, the staged record is the fallback), the
  updater writes it into the updated marker, and the relaunch
  runs `run.sh bench <workspace>`. The note is then read by the
  Bench that opens on that workspace, so it lands in the right
  chat. D1's guarantees are untouched: a successful apply still
  drops the stage, no launch loops, the deferred path still
  works, and a stage recorded by an older version (no workspace
  in it) relaunches exactly as before.
- E2: the Material Dial's Save button is renamed "Save preset".
  It always saved a preset for later; applying the material to
  the part is Close, and a bare "Save" read like it did that.
  The Help text, the dial's Saved-page hint, and the README now
  name the button the same way. The behaviour did not change.
- E3: the Recipes window's detail pane no longer says "No
  recipes yet" while recipes are listed. With recipes in the
  list but none picked, the pane says "Pick a recipe to see it
  here." (the Library window's pattern); "No recipes yet" shows
  only when the list is truly empty.
- E4: a failed update check is plain words everywhere. The
  check's own error string no longer carries the raw urlopen
  exception text ("<urlopen error [Errno 111] Connection
  refused>"): it reads "could not reach GitHub - check your
  connection and try again". The manual Check for updates
  dialog's exception path uses the same plain sentence instead
  of formatting the exception into the message.

## v1.16 - 2026-11-19 - The second user-audit fix round (D1-D14)

The 2026-11-18 hands-on user audit of v1.15 (1 P0, 1 P1, 12 P2)
worked as D1-D14. The audit report is
SKULLPT-user-audit-2026-11-18.md; the task list is
SKULLPT-task-list-2026-11-19.md. One P0 leads: the in-app
updater could restart-loop on its own leftovers, so this
version must reach existing installs by download, not through
the v1.15 updater.

- D1 (P0): the updater cannot restart-loop. run_update never
  dropped the staged .pending-update/ after a successful apply,
  so the relaunched Bench saw the leftover stage, spawned the
  updater again, and exited - forever. Both layers fixed: a
  successful apply now drops the stage as part of applying
  (after the swap and the updated marker, before the relaunch),
  and startup checks the outcome markers first - an updated
  marker, or a staged version equal to the running version,
  means the update already landed: the stage is dropped and the
  window opens. A genuinely waiting stage still applies at
  startup exactly as before. Regression tests drive the full
  cycle: stage, apply, then two simulated launches, both of
  which must open the window with no updater spawned.
- D2 (P1): a filed job opens read-only in the Render window.
  The part editor and the Material Dial are disabled up front
  with the reason on show ("Filed jobs live in the Library.
  Duplicate it to change it."), the Bake button's pattern. The
  eyedropper copy is refused the same way. Before, the editor
  took changes and bench.act only refused when the dial closed,
  throwing the work away.
- D3: the Debug Report reads its engine facts from
  workspace_state, the same source the status bar renders, so
  the two cannot disagree; the report says hf_token=missing
  when no token is saved.
- D4: a governor-refused image round records its reason on the
  batch (imagegen.generate is the choke point: images, reroll,
  and vary all pass through it; a user cancel records nothing).
  The Images window marks a zero-candidate failed batch
  "(failed)" in the list and shows the reason in the pane.
- D5: no visible "seat" wording. The Settings labels and notes,
  the Setup checklist details, the progress line, and the chat
  replies now say what the keys do: the Gemini key plans your
  builds and checks the results; the Groq key fixes drafts that
  fail a check; the fallback is "the local fallback model".
  Internal identifiers keep the word; visible text does not.
- D6: the Render window's render settings are disabled with no
  job loaded, and the note says these are the workspace
  defaults and that they change in the Settings window. With a
  job loaded, the job's own settings and note are unchanged.
- D7: the Engines tile lists all eight statuses, Ollama and the
  Groq key included, in the status bar's order.
- D8: the Library's empty state explains how entries get
  there (build a job, file it from the Jobs window); a search
  with no matches says so plainly.
- D9: the Latest render tile packs its content to the top,
  like the Engines tile, so the empty state does not stretch.
- D10: the part editor's value fields show blank, not 0.0,
  when no part is picked (a blankable spin box: only the
  display blanks, the value is untouched).
- D11: the Images batch list is newest first, by the batch's
  created stamp, in the window and in the workspace state.
- D12: the Settings "last render engine that worked" line
  shows a plain date (19 Nov 2026), not an ISO timestamp.
- D13: governor refusal wording is plain: how much RAM is
  free, how much must stay free, waiting is the fix. "floor"
  and "thrash" are gone from the refusal, the status bar's RAM
  label, and the Debug Report's RAM line.
- D14: the demo's completion line says it once: the action
  returns "X is in the Library" and the run line adds its own
  "demo: done - " in front, instead of the text stacking
  "demo: done - demo done - X is in the Library".

## v1.15 - 2026-11-17 - The audit finish + ask-first updates (A20-A35)

The 2026-11-16 hands-on user audit's remaining fifteen P2
findings, plus the Bench demo button, plus the standing-order
updater: a silent update check on launch, an ask-first verified
pull, and an ask-first restart. The audit report is
SKULLPT-user-audit-2026-11-16.md; the task list is
SKULLPT-task-list-2026-11-17.md. With this version the audit
list is complete.

- Verification fix: the two A35 demo tests raced the background
  demo build - one read the job while it was still in the
  'checking' state on the way to building, the other deleted its
  temp folder while the build was still writing into it. The
  tests now accept 'checking' as a real state on the way to
  building, and cancel the run and wait for it to finish before
  the temp folder is cleaned up. No product change.

- A20: the engine check runs the image engine instead of only
  looking for the file. A binary that cannot execute (a missing
  system library, a bad build) used to read Ready. The status
  check now runs it with --help, which needs no model and exits
  at once; the answer is cached for a minute so a status refresh
  never shells out every time.
- A21: the Blender-missing refusal no longer tells the user to
  set the DESIGNSHELL_BLENDER environment variable. All four
  sites (the build, the character build, the .blend measure, the
  .fbx measure) now say to install Blender through the installer
  (the Setup check does it). The variable still works for anyone
  who already uses it; it is just never shown to the user.
- A22: the status bar shows Ollama and the Groq key. It used to
  show Blender, the image engine, the image model, the Gemini
  key, the HF token, and Character Studio, but not the two
  settings the user most often checks after a first run. The bar
  now shows everything Settings shows, in the same order.
- A23: the status bar shortens cleanly. With Ollama and Groq
  added, the text is longer than the bar at 1366x768, and it
  used to cut mid-word with no indication. The status label now
  elides with an ellipsis when it runs out of room, and re-flows
  when the window is widened.
- A24: the example list starts with nothing selected. It used
  to show the first example on launch, which read as if the user
  had picked it. Pressing From example with nothing picked now
  logs "Pick an example from the list first" in the chat instead
  of doing nothing.
- A25: the Setup header names the buttons that are actually
  there. It used to say "Press Fix", but no button is called
  Fix; the buttons are Install, Pull the model, and Add in
  Settings. The header and the Help section name them now.
- A26: the no-key refusal names the provider plainly. It used to
  say "seat gemini/gemini-flash-latest has no key", which is
  jargon a new user has never heard. It now says "Gemini has no
  key - paste one in the Bench Settings window" (and "Groq" for
  the Groq seat).
- A27: the image-generation reply points at the Images window.
  It used to say the pictures would appear in the "Reference
  images section", a leftover from the removed web UI; there is
  no such section in the app.
- A28: the Library detail shows a plain date and only the files
  a user cares about. The filed stamp used to print as a raw
  timestamp ("2026-11-17T00:19:08+0000"); it now reads "17 Nov
  2026". The file list used to include the internal workings
  (.blender.py, .render.py, .stats.json, .build-note.txt); it
  now lists only models, renders, and pictures (.glb, .blend,
  .png, .jpg, .obj, .stl, .fbx, .gltf).
- A29: recipe summaries read in full. The detail used to stop
  at 200 characters, mid-sentence, with no way to see the rest.
  The summary now prints whole; the detail label word-wraps.
- A30: recipe starts and backups log in the chat. Both used to
  show only a Toast, which vanishes, so the user never saw the
  job start or the backup land. They now log in the chat as well,
  the same as the File-menu backup already did.
- A31: the part editor shows a material-spec part's material in
  the Material box. The combo used to sit blank for an object
  material, as if the part had no material at all (the breadcrumb
  below carried it). The combo is editable now and shows the
  breadcrumb as its text; the index stays unselected, so saving
  never writes the breadcrumb as a preset.
- A32: the material dial clears its knob when you change pages.
  The centre used to keep showing the old page's knob after a
  page change, as if it belonged to the new page. A fresh page
  starts with no knob selected.
- A33: image cards keep one height. A failed card's reason used
  to stretch its card (and its whole row) far taller than the
  others. Cards are fixed at 400 px, content top-aligned, the
  reason capped at 100 characters, and the grid pins its rows to
  the top.
- A34: the menu bar uses real menus. Render, Character, Images,
  Library, Recipes, and Settings used to sit in the menu bar as
  buttons mixed in with the File, Jobs, and Help menus. They now
  live in a Windows menu (with Jobs first), so the bar reads
  File, Jobs, Windows, Help.
- A35: the Bench gains a Demo action (Jobs, then Run the demo).
  The demo used to exist only on the command line. It builds the
  shop-panel example end to end and files it into the Library,
  on the heavy queue like a build, with the chat logging when it
  lands.
- Updater: silent check on launch, ask-first pull, ask-first
  restart. When the Bench opens it quietly asks GitHub whether a
  newer SKULLPT is out, off the UI thread. Up to date, or the
  check fails: nothing happens, no popup. An update exists: it
  asks "Update now?" and downloads nothing until the user says
  yes. Yes downloads the release zip and its .sha256 sidecar and
  verifies the checksum before touching anything; a mismatch, or
  a release with no checksum, installs nothing. Then it asks
  whether to restart now. Yes restarts with the update applied
  (the updater swaps the staged code in and relaunches the
  Bench, which says "Updated to vX.Y"); No leaves the verified
  update staged, and it applies the next time SKULLPT starts,
  re-verified first. Only code files are replaced - the
  workspace, key files, and .venv are never touched - and a
  backup of the replaced files is kept until the new version
  launches cleanly. If the swap fails, the old install is put
  back and the user is told why. Help, then Check for updates,
  runs the same flow by hand (with "open the release page" as a
  secondary option). Every release from v1.15 on carries a
  skullpt-vX.Y.zip.sha256 sidecar next to the zip. The
  single-instance check runs before the pending-update check at
  startup, so a second launch while the Bench is running hands
  off to it and never triggers an update swap underneath it
  (caught in verification: the updater only waits for the process
  that spawned it).

## v1.14 - 2026-11-17 - The user-audit fix round (A1-A19)

The 2026-11-16 hands-on user audit ran the shipped v1.13 as a
user at 1366x768 and found 35 findings; this version fixes the
two P0s and all seventeen P1s. The audit report is
SKULLPT-user-audit-2026-11-16.md; the task list is
SKULLPT-task-list-2026-11-17.md. The P2 items (A20-A34) and the
Bench demo button (A35) are v1.15.

- A1: the Render window's right panel scrolls. With a job loaded
  it holds more than fits on the screen, and without a scroll
  area Qt squeezed the input rows below their font height, so
  the part editor and render settings were half-clipped and
  unreadable. Every other window already scrolled; Render did
  not. The scroll area also exposed a second defect the plain
  layout had hidden: a scroll area never squeezes content below
  its minimum width, so the panel's unwrapped note labels (the
  bake note was 872 px), the long displacement checkbox text,
  the wide engine/tier combos and the six-wide thumbnail row
  forced the panel wider than the window, sliding the Dial
  button and the buttons' own text off the right edge. All of
  it is fixed at the source: the notes wrap, the displacement
  cost moved to a tooltip, the combos size to a short minimum
  (the full text still shows in the dropdown), the position/size
  spins cap at 64 px, and the thumbnails sit in a three-across
  grid. The panel now fits its viewport at 1366x768 with the
  Dial button fully inside the window.
- A2: the Engines tile pins its content to the top. The tile
  stretches to the grid row's height, and the centred status
  label used to drift below the visible area, so the tile looked
  empty. The label is top-aligned now, with a stretch below the
  Open Settings button. (The skipped-jobs tile gets the same
  treatment.)
- A3: job cards show the plain summary only. The raw parts list
  (positions, sizes, mirror settings, colour codes) used to
  print verbatim after the summary, defeating the plan gate and
  making the cards tall enough to stretch the whole grid row.
  The card shows the name, the description's own summary (cut at
  a word boundary) and the parts by name only; the full
  description is one click away on the new Details button,
  which opens a read-only dialog. The selected-job strip shows
  the same plain summary, whole (A14).
- A4: image rounds report back in the chat. The chat turn used
  to discard the run id, so after "Generating 3 candidates..."
  the chat went silent forever, even when all three failed
  within seconds. The run id travels back with the reply now,
  the Bench tracks it, and when the round finishes the chat
  hears one plain line: how many pictures landed, and why not
  when none did. Rerolls and vary rounds report the same way,
  and a reroll counts only its own round's candidates.
- A5: a failed picture shows why, in plain words, and Keep and
  Reject go grey on pictures that do not exist. The batch record
  held the engine's error but the card showed only "State:
  failed"; the reason now comes from imagegen.plain_error, which
  turns the known failure shapes (glibc too old, timed out,
  engine would not start, out of memory) into sentences a user
  can act on. Clicking Keep on a missing file no longer pops an
  error with a full internal path, either.
- A6: a disabled primary button goes fully grey. The old
  disabled-amber mix (amber 55% toward canvas) still looked
  amber, so users pressed dead buttons. Disabled #primary now
  uses the same canvas-soft background and muted text as every
  other disabled button; the amber-disabled token is gone from
  the design tokens.
- A7: the Images window is no longer a dead end when empty. It
  has a Generate images row (describe a picture, press the
  button or Enter) and the empty text points at it and at the
  chat. A batch started here is a normal Bench action, so the
  chat hears when it lands (A4).
- A8: Bake is offered only when it can run. The button stays
  greyed out until the job is built and holds a material with a
  recipe, and hovering over it says why: a UI-component, website
  or graphic job "has no 3D model to bake", an unbuilt 3D job
  needs building first. The command-line bake refusal says the
  same for jobs whose kind never has a 3D model, instead of
  lying that the job needs building.
- A9: the bake refusal says "a material with a recipe" instead
  of "an object material". The dial calls them materials; that
  is the only word the user has ever seen.
- A10: the part editor is blank and grey with no part selected.
  It used to show made-up defaults (Position 0.0, Material
  "black_metal") with an amber Save button, implying a part
  existed to edit. The fields clear and disable together, and
  the note still says "Select a part to edit it."
- A11: the Dial button sits fully inside the window with a job
  loaded. Fixed by the A1 panel-width work above (the scroll
  area alone made it worse, not better) and guarded by a pixel
  test that checks the button's global rect against the
  window's.
- A12: with no job loaded, the render controls show the
  workspace defaults (Balanced, 640 px, 24 samples), not the
  first item in each list (Draft, 128 px, 1 sample). The save
  button stays disabled until a job is loaded, because there is
  nothing to save the settings to.
- A13: the chat takes a third of the Jobs window's width, not a
  quarter, and the hint itself is shorter ("make / picture of /
  approve / build / file / status", 306 px in the shipped font),
  so all six verbs show in the 352 px input. The first version
  of this fix measured the hint in the test font and still cut
  "status" to "st..." in the shipped font; verification caught
  it and the test now measures with the real font plus a margin
  for the frame.
- A14: the selected-job strip shows the whole plain summary. The
  48 px height cap is gone (the card summary is bounded by
  construction, so the strip cannot grow without limit), and
  hovering shows the description's own summary.
- A15: the dial's mode button names the mode it is in: "Simple"
  in Simple mode, "Advanced" in Advanced. It used to read
  "Advanced" in both modes, with nothing showing which was
  active. The stylesheet gains a QPushButton:checked rule, so
  the checked state reads amber too.
- A16: Save character is greyed out with no character job. The
  button was already disabled in that state; only its
  amber-while-disabled styling lied about it, which A6 fixes
  globally.
- A17/A18/A19: the Help index lists all seven windows (Character
  Studio and Recipes were missing), no longer promises starting
  from a description file (there is no such button; it points at
  the From example button instead), and the Render settings
  section lists the material quality tier (Draft / Balanced /
  Final).

## v1.13 - 2026-11-16 - The material system, phase 3 and final (M12-M14)

The PolyOrganic-inspired material system, final phase: PBR pack
baking, quality tiers, and true displacement. Nothing of
PolyOrganic itself is used - it is a closed $29 add-on with no
repo; the ideas are implemented from scratch here. The design doc's
metallic note (§4g, "metallic is not baked separately") is
deliberately overridden here: the task list asks for metallic
where the family uses it, and metallic is always a constant per
part, so its map is a flat grayscale PNG written host-side - no
Blender pass is faked for it.

- M12: PBR pack baking. After a job is built, Bake PBR maps
  (Render window, or `bake <workspace> <job>` on the command
  line) bakes each object material into colour, roughness,
  normal and height maps in the job's output folder (Cycles, 1
  sample, CPU; one material at a time, one map at a time, one
  image in memory at a time), plus a flat metallic PNG where the
  family uses it. Bake resolution is capped at 1024 and follows
  the material tier (Draft 256, Balanced 512, Final 1024). The
  bake report lands in bake-report.json and merges into the
  build report; the maps travel into the Unreal package, and the
  import script brings them into Unreal alongside the model
  (colour maps sRGB, the data maps not). Named gap: glass does
  not bake - its look comes from transmission, not surface maps
  - and the bake report records it with the reason.
- M13: quality tiers. Draft / Balanced / Final, per job (the
  Render window's Material quality control, saved with the
  render settings) or as a workspace default (Settings, or
  `settings --material-tier`). Draft drops the wear layer, the
  knots/chips/frost branches, and one fine-detail node per
  family; Balanced is the full recipe; Final adds one
  fine-detail noise node plus a merge node to the bump chain
  and bakes at 1024. The build report lists the tier used and
  the node counts; the dial's previews use Draft. The pruning is
  systematic (materials.node_count is tier-aware, and the recipe
  branches on the same conditions), so predicted and measured
  counts still agree.
- M14: true displacement, opt-in per material, off by default
  (a checkbox in the part editor, only for object materials).
  The part is subdivided at level 2 (SIMPLE, 16x triangles) and
  the bump height drives the Material Output's Displacement
  socket. The triangle budget gate counts the denser mesh, and
  the build turns displacement off with a plain note (in the
  build report and the job log) when free RAM is below the
  governor's floor plus a 512 MB margin - the setting stays on
  in the description. Honest limits: glTF cannot carry true
  displacement, so the GLB holds the dense mesh and the
  displacement itself shows in Cycles renders only; a material
  with no bump chain (glass without frost) cannot displace, and
  the build report says so.

## v1.12 - 2026-11-16 - The material system, phase 2 (M7-M11)

The PolyOrganic-inspired material system, second phase: ten more
families, nine layouts, the wear layer rendered, the dial's Life
page, real-world centimetre sizes. Nothing of PolyOrganic itself
is used - it is a closed $29 add-on with no repo; the ideas are
implemented from scratch here, and the wood recipe's structure
follows the MIT video-to-blender NK Wood Grain group (attributed
in the README). Tile and carpet are not in this phase: neither is
named in the task list's M7 set, and they are not invented here.

- M7: ten more families (brick, stone, marble, concrete, metal,
  fabric, leather, ground, paint, glass), 51 styles across 11
  families, each with its own parametric recipe on Blender's
  standard nodes, its own knobs, and per-style defaults. Metal
  styles carry real metallic values; glass carries real
  transmission (its tint is baked into the base colour host-side
  so the viewport, dial, and Blender all agree).
- M8: nine layouts - Boards, Parquet, Herringbone, Chevron for
  wood; Stack, Stretcher, English, Flemish, Basket Weave for
  brick; Stack, Stretcher for stone and concrete; Solid
  everywhere. The Brick node carries Stack (Bias 0) and Stretcher
  (Bias 1) natively; English, Flemish and Basket Weave mix two
  Brick nodes by row/course parity; the wood layouts rotate the
  grain per cell on a floored-modulo 3-axis checkerboard. Bond
  layouts rotate the part's largest face onto the texture plane.
  Named gap: herringbone and parquet show the grain pattern but
  no plank/block seams - a joint mask would need ~10 more nodes
  and break the <40 budget with wear on.
- M9: the wear layer renders, through one shared "SKULLPT Wear"
  node group per .blend (32 nodes inside it, one group node per
  worn material): dirt and dust settle on upward faces, grime in
  crevices, edges wear light, moss, rust, chips, scratches, and
  wet darkens and slicks. Moss only grows on wood, stone and
  ground; rust only on metal (the dial hides them elsewhere).
  Edge wear uses Geometry Pointiness, which is 0 in EEVEE - edge
  wear shows in Cycles renders only. Glass transmission likewise
  renders in Cycles; EEVEE shows the tint colour opaque.
- M10: Simple mode curates 3-4 knobs per family (seed, scale,
  and the ones that matter most); Advanced shows everything.
  Preview renders cover the new families, layouts and wear,
  still hash-cached and off the UI thread. The dial has ten
  pages; number keys 1-9 pick pages 0-8, 0 picks Saved.
- M11: every pattern size is a real size in centimetres - a
  floor board 12 cm wide, a brick 21.5 by 6.5 cm, a parquet cell
  30 cm square, a herringbone plank 60 by 12 cm, a stone block
  40 by 20 cm. Bond cells are uniform (one block height on both
  face axes) so the Brick node's single mortar size is the same
  real width on both axes.
- Node budgets: every family's solid recipe stays under 25
  nodes; every family/style/layout/wear combination stays under
  40 with wear (worst case: herringbone wood with knots and
  wear, 35). Counts are predicted host-side and measured in the
  build; the wear group's own count is reported in stats.json.
- The planner's material vocabulary (live.py) now covers all
  eleven families, their styles, layouts, and wear keys.
- Flow edge case, recorded: with flow at 1 (grain straight up)
  plus a rotation layout (parquet, herringbone) on a floor, the
  layout rotation falls back to tilting the grain per cell, so
  blocks read as end-grain against side-grain - visible, but
  not the standard parquet look.

## v1.11 - 2026-11-16 - The material system, phase 1 (M1-M6)

The PolyOrganic-inspired material system, first phase: object-form
materials, a parametric wood recipe, the Material Dial, presets,
and the eyedropper. Nothing of PolyOrganic itself is used - it is
a closed $29 add-on with no repo; the ideas are implemented from
scratch here, and the wood recipe's structure follows the MIT
video-to-blender NK Wood Grain group (attributed in the README).

- M1: material-spec object form in descriptions {family, style,
  layout, params, wear}, closed vocabularies in validation, the
  string form untouched, breadcrumbs in the summary.
- M2: parametric node-tree builder on Blender's standard nodes
  (Principled BSDF + ring/fibre/blotch/bump chains); node counts
  predicted host-side, measured in the build, listed in the build
  report; under 25 nodes per material (17 base, 23 worst case).
- M3: the Material Dial widget (Render window / part editor):
  9 pages, draggable, minimise-to-bar, Simple vs Advanced, search,
  Surprise (seed recorded), Save; live base-colour recolour plus
  a Blender preview render on knob release, cached by spec hash,
  never blocking the UI thread. The dial's idle centre hint now
  wraps instead of clipping at both edges (verification catch,
  pixel regression test in test_v21).
- M4: wood family (oak, white oak, walnut, maple, cherry,
  weathered) + Solid/Boards layouts; pattern sizes in centimetres
  (a floor board is 12 cm wide); grain along the longest axis.
- M5: saved presets in materials.json in the workspace (backed up
  with it), Surprise, breadcrumb, the empty state.
- M6: eyedropper copy between parts (Ctrl+click) - a snapshot,
  not a link.
- Wear values validate and save but do not render yet (M9, v1.12);
  the dial has no Life page until they do.

## v1.10 - 2026-11-16 - The P2 audit fixes (N22-N50, N52-N54)

The P2 findings from the 2026-11-15 audit, all closed. The
headline: the viewport draws real imported mesh geometry instead of
boxes, character LODs keep their skins, and the cloud mesh has a
fallback Space proven healthy by a fresh probe of 99 public clones.

- N22: damaged seats, description, and job files fail in plain
  words ("this file is damaged") instead of crashing on a
  traceback; a damaged build report falls back to the output
  listing.
- N23: style colors are validated - `surface` must be a #RRGGBB
  hex, `accent` and `text` a hex or a CSS color name.
- N24: a damaged or missing library index rebuilds itself from
  the per-folder manifests, and heals by saving.
- N25: description snapshots rotate - the current name is newest,
  `.1` through `.5` the previous five.
- N26: dead code removed (`texture_px` check, the accent payload
  in the Blender export) and stale module docstrings refreshed.
- N27: `sits_on` checks real footprint overlap (both axes, more
  than a touch); edge-touching does not count.
- N28: the game-ready gate accepts the `max_triangles` budget
  alias, like the governor.
- N29: the run list shows all running, cancelling, and queued
  runs plus the last 8 finished, in order.
- N30: ingest guards against malformed GLBs (plain ValueError)
  and slow Blender reads (a 10-minute timeout, plainly worded).
- N31: Qt slots that can fail (opening a library entry as a job,
  saving a debug report) warn instead of crashing.
- N32: the Hugging Face token is checked against Hugging Face
  before it is saved; an invalid token is never stored.
- N33: workspace backup runs off the UI thread (a background run
  in the Bench, a background call in Settings).
- N34: the Setup window reads the installer's exit code - 0
  refreshes, 3 is a plain "Install cancelled", anything else
  warns with the code.
- N35: the Ollama model pull streams progress (the button shows
  the latest line) and the pull itself is deadline-bounded.
- N36: Character Studio's form and save work before the studio
  is installed; only the skin picker waits for the skins, and
  only the Build button is gated.
- N37: saving a camera refreshes the Render window without
  re-framing, so the saved view survives.
- N38: the Images toast says "kept.", the Groq note is a proper
  sentence, and the photo picker only offers formats the mesh
  step accepts.
- N39: logging - `skullpt.log` in the workspace (rotated, 2 MB
  x 2), a ring buffer whose tail the debug report carries, and
  an exception hook that logs tracebacks.
- N40: no hardcoded `/home/xprnc` paths left in the Bench or
  the README.
- N41: `_preserve_mesh` compares files by size, then streamed
  SHA-256 - never whole-file bytes.
- N42: the critic judges at most 8 renders per build and names
  the skipped ones in the build report.
- N43: the cloud mesh caps downloads at 256 MB (chunked, refuses
  past the cap) and the photo error names all three formats.
- N44: installer hardening - the Ollama script is pinned to the
  v0.40.16 tag and verified by SHA-256 (the old comment claiming
  the script verified itself was wrong); the progress dialog is
  cancellable (exit 3, "Install cancelled"); nested MPFB/assets
  zips are flattened one level; a new Blender lands beside the
  old one and swaps in only after `--version` proves it runs,
  with the old one restored on failure.
- N45: README rewritten where it had gone stale - the Bench
  section describes the nine windows, the image step covers vary
  and guidance (v1.6) and batch size (v1.10), the dead photo
  route lines are gone, the module list is current, and the
  test count is current.
- N46: DESIGN.md names v1.10, counts nine windows, and records
  the amber as the fixed `#f5a623` token.
- N47: the Help text names the Unreal package's real contents
  (the .glb, the .blend, the description, the import script, the
  README).
- N48: image batches take a width and height; `vary` keeps the
  source batch's size.
- N49: the dead SF3D/TripoSR intake route is gone, and the JPEG
  dimension probe reads past 64 KB of marker segments.
- N50: plans and chat cancel - the live-seat call stops at once
  (SeatCancelled, never mistaken for a failure), and a cancelled
  vision call returns the job to approved.
- N52: the viewport draws real mesh geometry - `glb_node_triangles`
  reads a GLB's triangles per node (indexed and non-indexed,
  strided attributes, node scale and translation, 250k-triangle
  sampling cap) and the Render window draws them, cached per
  file.
- N53: character LODs keep their skins, and bevels are hidden for
  the LOD pass. Honest note: the audit said the old LODs were
  unskinned, but a check against real Blender 4.5.9 on a real
  shape-keyed MPFB human (plus a posed-armature test) showed the
  v1.9 LODs already kept their skins - the exporter special-cases
  armatures. The real defect was bevel baking inflating LOD
  triangle counts (a 12-tri box became 54 tris at lod1), fixed by
  hiding bevels for the LOD export. A first v1.10 attempt
  (duplicating meshes and applying DECIMATE directly) was
  reverted: Blender refuses to apply any modifier to a mesh with
  shape keys, so it broke every character build.
- N54: the fallback Space is `cpuai/TRELLIS-2`, proven healthy
  by a probe of 99 public clones on 2026-11-16 (3 running, 1
  sleeping, the rest paused or in error; `zeptotenshi/TRELLIS.2`
  is the healthy second choice, sleeping when idle).
  `DESIGNSHELL_CLOUDMESH_FALLBACK_URL=none` disables it.

## v1.9 — 2026-11-16 — The audit fixes (N1–N21 + N51 + N55)

The P0+P1 findings from the 2026-11-15 audit, all closed. The
headline: cancelling a run now actually stops it, Blender's output
streams live into the progress bar, and the installer fails honestly
instead of failing the whole install on an optional piece or claiming
a success it did not earn.

- N1: the Images window no longer crashes on batches - `refresh`
  reads the batch `slug` (the field state dicts carry) and computes
  kept/pending from the candidates' statuses.
- N2: the cloud-mesh preflight reads the Hugging Face token from
  Settings (`token_value(workspace=...)`); no token is a plain
  refusal, not a crash.
- N3: `.obj` import uses `bpy.ops.wm.obj_import` (Blender 4.0+) with
  the legacy `import_scene.obj` operator as fallback.
- N4: the part editor leaves hex/unknown materials alone (blank combo
  + a note, instead of forcing black metal) and only writes bevel /
  radius where the part already has them or the value is nonzero.
- N5: only the exact model file counts as present, in the shell
  (`find_model`) and the installer (`find_sd_model`) - a guidance
  .gguf in the same folder no longer passes for the main model.
- N6: duplicating a job copies its job-folder files - the mesh GLB
  and the reference image when it lives in the job folder (repointed
  in the copy's description). Shared files outside the folder are
  still shared, not copied.
- N7: mesh resolution is job folder first, then the workspace root;
  the working-directory candidate is gone, so a stray file in the
  launch folder can no longer shadow the job's mesh.
- N8: real cancel - a new `skullpt/subproc.py` runs Blender and
  sd-cli in their own process group and kills the group on cancel
  (no orphaned processes), and the Bench shows a "cancelling" state
  while the kill lands. The queue treats a cancelling run as busy,
  so the next waiter never starts under a dying run.
- N9: live Blender progress - the two-phase run streams Blender's
  output lines into the Bench progress text (throttled, "Saved:"
  lines always through) and advances the fraction as renders land.
  The image engine's lines stream the same way. Blender runs with
  PYTHONUNBUFFERED so the lines arrive live, not in bursts.
- N10: the legacy web UI is removed - the HTML Bench, the viewer
  page + server, and the webbench/view/snapshot CLI commands. The
  Image Picker page (`pick`/`decide`) is KEPT: the Code Forge bridge
  drives it from the phone browser, so removing it would break the
  bridge. The viewer geometry (part boxes, bounds, cameras) stays -
  the Qt viewport draws on it.
- N11: the installer checks every step explicitly (the worker-entry
  `if` suppresses errexit inside `do_install`, so nothing may rely
  on `set -e`). Blender's unpack and privileged install are checked
  and stay fatal; the image-engine build and the Character Studio
  install moved into checked helper functions.
- N12: sd.cpp is pinned to the verified commit
  32d516c0197ed5ca31305b8575e14eb1451fad33 - the installer fetches
  that exact commit (plus submodules), not upstream master HEAD.
- N13: the open-asset filter adds .obj/.stl/.fbx alongside .glb/.blend.
- N14: the planner spec carries the character vocabulary (11 MPFB
  macro sliders, required skin, rig list with game_engine default),
  and `plan --kind project` refuses plainly before the seat is asked
  (no builder for projects yet). Unknown kinds refuse the same way.
- N15: the vision patch loop applies to scenes only - a character
  build's critique now says so plainly instead of silently skipping
  the loop.
- N16: version strings come from `__version__` everywhere (About,
  Help).
- N17: Blender is settled - the installer pins 4.5.9, Help says
  "4.5.9 or newer".
- N18: the debug scrub redacts `gsk_` (Groq) and `AIza` (Google)
  keys alongside the existing prefixes.
- N19: Recipes in the Bench - a Recipes window lists the graduated
  templates and starts a new draft job from one (the plan gate still
  applies), reachable from the icon rail and the menu bar.
- N20: no em dashes in visible text anywhere - the Bench detail
  lines, chat replies, CLI help, installer dialogs, and both
  .desktop comments. A test fails on any em dash in the Python
  sources.
- N21: no environment-variable framing left - the chat help, the
  no-key reply, the CLI help, and the intake routes all point at
  Settings; the dead env-only `_planner_ready` is deleted.
- N51: MIT license (LICENSE at the tree root, Copyright (c) 2026
  Broke n' Bored Studio).
- N55: installer hardening for the real-PC failure - the EXIT trap
  is installed (it existed but was never wired up), so any
  unexpected abort records an INSTALL-FAILED reason naming the step
  it died on; optional components (image-engine build + build-tools
  heal, image-model download, Character Studio) degrade to WARNING
  instead of failing the install; warnings accumulate instead of
  overwriting each other; a failed launcher warns instead of
  reporting a success it did not earn. Python and Blender stay
  fatal, and the venv/PySide6 path stays warning-level by design (a
  missing python3-venv must not brick the whole install).

## v1.8.1 — 2026-11-15 — The new icon

- NEW ICON: the desktop icon is now a stone sculpture of a skull
  with a sculptor's chisel leaning against it (`skullpt-icon.png`,
  512x512), replacing the flat cartoon skull SVG. The old icon
  looked like a virus; the new one says what SKULLPT is - sculpting.
- AMBER ACCENT UNCHANGED: the Bench accent is still `#f5a623`. It
  was sampled from the old icon's amber crack at runtime (v1.5-v1.8);
  a raster icon has no hex to sample, so the sampled value is now
  the fixed documented token (`qtdesign.AMBER()`), and the contrast
  table still validates it.

## v1.8 — 2026-11-14 — The seamless install (S1–S6)

The double-click install now installs everything, the keys are set
up in the app, and a first-run Setup check lists anything still
missing with a Fix button for each. No terminal, no environment
variable, no manual download anywhere in the flow.

- FULL INSTALL BY DEFAULT (S1): the default run installs Blender
  (pinned LTS — a newer installed Blender is never downgraded, and
  the pinned version is never reinstalled when it is already there),
  the image engine built from source plus its model, Character
  Studio (MPFB2 plus the system assets pack, skipped when already
  installed), and Ollama with the local model pulled. The `--with-*`
  flags are kept for compatibility and change nothing now. The
  progress steps cover the longer install honestly (5 Python, 15
  Bench, 20 Blender, 32 image engine, 50 Character Studio, 60
  Ollama, 70 tests, 85 finishing, 100 done, with install sub-steps
  at 22/34/42/52/62/66 when the work actually runs). The installer
  discloses the total download before anything starts — up to about
  7.7 GB on a fresh machine, measured from the real sources
  2026-11-14: PySide6 84,346,433 bytes, Blender 4.5.9 377,929,956
  bytes, the sd.cpp source about 700 MB (a shallow recursive clone
  occupies 715,260,125 bytes on disk), the LCM model 2,134,675,232
  bytes, MPFB 45,956,992 bytes, the assets pack 280,737,770 bytes,
  the Ollama bundle 1,545,767,640 bytes, qwen3:4b about 2.5 GB.
  Anything already installed is skipped.
- OLLAMA INSTALL + MODEL PULL (S2): the installer runs Ollama's
  official install script with one GUI password prompt (there is no
  .deb — the script installs to /usr, creates the ollama user, and
  sets up + starts the systemd service; it verifies its own bundle
  against the release's sha256sum.txt), starts the service when an
  existing install has it stopped, waits for the server to answer
  on 127.0.0.1:11434, pulls qwen3:4b (the model the fallback seat
  already names), and confirms the model is listed before reporting
  success. An Ollama failure is not fatal: the install completes
  and says plainly, in the GUI, that the local model is missing and
  the Bench's Setup check will offer to fetch it. New `ollama`
  module: server/model status (cached 30 s so a down server never
  stalls a refresh), model pull with a plain-language result.
- IN-APP KEY SETUP (S3): Gemini and Groq keys are pasted and saved
  in Settings, following the T9 HF-token pattern exactly — the key
  is checked against the real provider before saving (one read-only
  models-list call; a key that does not validate is never saved),
  then stored in the workspace only (`gemini_key.key`,
  `groq_key.key` — mode 0600, gitignored, never shown back, never in
  a backup, never in code or the repo). The seats read the
  environment first, then the key file — `live` threads the
  workspace through the planner, chat, repairer, and critic paths,
  and the builder's critic choice uses the same check. A "Get a
  key" button opens the provider's key page in the browser, as a
  fallback for someone who does not have a key yet; the primary
  flow is pasting the key you already have. The "Set the
  GEMINI_API_KEY environment variable" text is gone everywhere, as
  are the manual-download fix texts — every fix is in-app.
- FIRST-RUN SETUP CHECK (S4/S5): the Bench verifies every engine on
  launch (Blender, image engine, image model, MPFB2 + assets,
  Ollama server + model, Gemini key, Groq key, HF token) and, when
  something is missing, shows one plain-language panel with a Fix
  button for each item — engine fixes run the installer (which only
  downloads what is missing), the model fix pulls it in a
  background thread, key fixes open Settings. It shows once per
  launch, with "Remind me later", and reopens any time from File,
  then Setup check, or from the button in Settings. Settings gains
  the two status lines the real-PC screenshot showed were missing:
  Ollama (server up/down + model present/missing, with a fix line
  that says which) and the Groq key.
- WINDOWS OPEN MAXIMIZED, NOTHING CLIPPED (S6): every window opens
  maximized on first run — a saved geometry still wins after that,
  unless it is under the usable floor (900x560), in which case
  maximized wins and the normal geometry is widened so un-maximizing
  lands on a usable size. The Settings content scrolls, the engine
  rows are name + wrapping status (not a form column), and every
  long label wraps — no text ever runs off an edge. Verified by
  geometry checks under Xvfb at 1366x768, not by string assertion.
- ALSO IN THIS RELEASE: the dependency report and debug report show
  the Ollama and Groq status (set/not set, never a value); the
  Help index gains a Setup section; the stale "never written to any
  file" line in the README (wrong since v1.5 saved the HF token) is
  corrected; the About line in Help says v1.8 (it still said v1.6).

## v1.7 — 2026-11-14 — Character Studio (T26, the last task-list item)

The final item on the task list: a rigged human, built headless by
MPFB2 inside Blender, shaped in a sixth Bench window. Character
builds are real builds now; only `project` still fails loudly.

- CHARACTER STUDIO (T26): a description of kind `character`
  carries a `character` block — 11 MPFB macro sliders (gender,
  age, muscle, weight, proportions, height, cup size, firmness,
  race_asian, race_caucasian, race_african), a skin (required —
  without one the human stays grey), and a rig (GameEngine by
  default). The new `blender_character` exporter builds the human
  through MPFB2's own `HumanService.deserialize_from_dict` with a
  human_info dict, then reuses the scene build template for props,
  stats, LODs, collision, GLB and .blend, and the shared two-phase
  run (build, then renders). The budget estimate adds the measured
  human count (34,048 tris: body 26,756 + low-poly eyes 172 +
  teeth 7,120, measured from a real MPFB 2.0.18 build); the
  game-ready gate still enforces the exact post-build total.
  Every human gets low-poly eyes and the base teeth, so the
  renders show a finished face. The skin uses the plain PBR
  (GameEngine) material, the one that exports cleanly to GLB.
  Character LODs keep their skins (the v1.7 line that called them
  baked and unskinned was wrong - a check against real Blender
  showed the v1.9 LODs already kept their skins); from v1.10
  bevels are left out of the LOD pass so LODs stay smaller than
  the main GLB.
- GOVERNOR LOCK RACE (found in verification, fixed here): the
  heavy-job lock treated an empty lock file as stale and stole
  it — but an empty file is usually a contender that just created
  it and has not written its pid yet. Under load both contenders
  reported "won" and two heavy jobs could run at once. Acquire
  now waits and re-reads an empty file before deciding it is
  orphaned, so a live contender is never stolen from.
- INSTALLER OPTION: the `--with-character-studio` option
  downloads MPFB 2.0.18 (45,956,992 bytes, SHA-256 published by
  the Blender Extensions platform) and the MakeHuman system
  assets pack (280,737,770 bytes, SHA-256 measured from the real
  download; files2 primary, files backup mirror), installs the
  extension with Blender's own `extension install-file` command
  (manual unzip fallback), and unzips the pack into MPFB's data
  folder. Both downloads resume and are SHA-256 verified, like
  the Blender tarball; `download_verified` takes an optional
  fallback URL now. Blender has to exist first — without it the
  option refuses plainly. The dependency report shows the studio
  status. Nothing about the studio is in the zip or the repo.
- MPFB2 AND BLENDER 5.3.0: 2.0.18's manifest declares
  `blender_version_min = 4.2.0` with no upper bound, and the MPFB
  docs say "Blender 4.2 LTS and newer" — nothing declares 5.3.0
  unsupported. But 2.0.18 predates Blender 5.3 and the MPFB team's
  tested range runs through 5.2, so 5.3.0 is unconfirmed by them;
  the README says so honestly, and the first real 5.3.0 character
  build is still an open verdict. Verified in sandbox Blender
  4.5.9: extension installs, human builds headless with skin and
  GameEngine rig (53 bones), GLB exports with its skinned
  armature.
- CHARACTER STUDIO WINDOW: the sixth Bench window (left rail icon:
  Lucide `user`, newly vendored). Character-job picker plus new
  character, 11 sliders (0-100% with live values), skin picker
  with 96px thumbnails from the assets pack, rig picker, Save
  (snapshots first, returns the job to the plan gate), and a gate
  button that follows the job's state. When the studio is not
  installed the window says so plainly and the form stays
  disabled; creating a job still works. The menu bar and the
  engine tile/status bar gain the Character Studio entry, and the
  Settings window lists it with the installer fix.
- VIEWPORT MANNEQUIN: a character job's viewport shows a
  human-shaped stand-in (leg and arm cylinders, torso capsule,
  head sphere) at the human's height and build from the sliders,
  feet at z=0 — the bounds follow it, so a partless job frames
  the human, not the default cube. Clicking it says the human is
  edited in Character Studio; the Iso camera frames the human
  (plus props, when the job has them).
- RIGS: GameEngine (default), GameEngine with breast bones,
  Default, Default no toes, CMU, Mixamo, Mixamo Unity, OpenPose,
  Rigify, Rigify with toes — MPFB's built-in set, validated
  against the extension's own rig files. Rigify rigs make the
  build script enable Blender's bundled Rigify add-on first
  (verified: a rigify.human build lands with a 185-bone
  armature).
- SMALL FIXES IN PLACE: the scene build script is now
  `build_payload` + `render_build_template`, and the two-phase
  Blender run is shared (`export_blender_with_build_script`) —
  the scene exporter calls the same code it always did, and the
  character exporter reuses it instead of duplicating it. A
  slider value of 0.0 was read as "missing" and replaced with the
  0.5 default (a falsy-`or` bug, caught by the new tests) — fixed
  in the bounds and the payload normalization. Job state saves
  atomically now (write beside job.json and rename): the
  background-build poll used to read an empty job.json when it
  landed mid-write and crash on JSON — found by the v1.7
  verification run. The installer tests staged a copy of the tree
  including a real .venv when one existed, so the nested installer
  reused it and ran the real suite instead of the stubbed one —
  and the real suite contains installer tests, which staged
  another copy and ran another installer, recursing until the
  timeout (found by the v1.7 installer sim, from an installed
  tree). The stage now excludes .venv. The v1.4 T3 test for
  character builds now asserts the new behavior (the job reaches
  the exporter); the project test is unchanged.

## v1.6 — 2026-11-14 — the P2 list: mesh pipeline, queue, render settings, guidance, backup

The P2 task list (T21–T30, minus T26) plus the Blender performance
items P3 and P4. T26 Character Studio was designed and split to v1.7
(the design note lives with the task list) — it is a second making
engine on its own, and whether MPFB2 runs on Blender 5.3.0 is still
unconfirmed. Character builds still fail loudly, as in v1.4.

- CLOUD-MESH GLB INTO THE PIPELINE (T21): a Blender build of a
  job with a mesh imports the mesh itself (`bpy.ops.import_scene`)
  and skips the stand-in boxes; added parts still build normally.
  `unreal-package` copies the job's mesh into the package and uses
  it as the main asset when no Blender build exists yet (a .stl is
  copied for reference but never the main asset — Unreal's importer
  does not take STL). Lineage records the mesh source.
- PLANNER REPAIR LOOP (T22): the repairer seat is back in the
  defaults (Groq gpt-oss-20b). A draft that fails validation gets
  ONE repair attempt — the repairer first, the planner seat when
  the repairer has no key — and the plan record notes whether the
  draft was repaired and by whom. A repair that still fails says
  so, naming both attempts.
- CRITIC JUDGES EVERY RENDER (T23): the vision critic looks at all
  of a build's renders in one call and the build report records
  which renders it judged. The Build Report dialog now shows the
  real critique (it was reading keys the critique never had, so it
  always showed a blank verdict — fixed in place).
- JOB QUEUE (T24): a second build while one is running queues
  instead of colliding on the heavy-job lock; queued builds run in
  order, report their position, and can be cancelled before they
  start. The Bench's run poller no longer treats a queued run as
  finished (it used to drop it and log it as failed — fixed in
  place). Image generation and rerolls join the same queue.
- RENDER SETTINGS IN THE UI (T25): engine (auto, EEVEE, Cycles),
  resolution (128–4096), samples (1–512), and denoise — workspace
  defaults in the Settings window, per-job override in the Render
  window, and `settings --render-*` on the CLI. The resolution
  order is job, then the workspace defaults the user actually set,
  then a description's budget.preview_px (older descriptions keep
  rendering as they did), then 640. Changing settings never sends
  a job back to the plan gate.
- IMAGE-STEP V2 (T27): `vary` makes img2img variations of a kept
  candidate into a new batch (the Images window has a Vary button,
  enabled only for kept candidates). `generate` takes guidance:
  `--init-img`/`--strength` for img2img, `--control-net`/
  `--control-image`/`--control-strength` for ControlNet, and
  `--ip-adapter`/`--clip_vision`/`--ip-adapter-image` for
  IP-Adapter — all flags verified against the real source-built
  sd-cli. Guidance models live in `~/design-shell-models/` and are
  found by name; missing model or image is a plain refusal before
  the lock is taken.
- CLOUD-MESH HARDENING (T28): the upload is retried once on a
  transient failure and the GLB extraction twice; a fallback Space
  can be set with `DESIGNSHELL_CLOUDMESH_FALLBACK_URL` (none ships
  by default — every public TRELLIS.2 clone checked on 2026-11-14
  was paused or in error); the SSE queue position and wait time
  reach the progress callback; photos bigger than 1024 px on the
  longest side are downscaled before upload (stdlib PNG decode and
  re-encode — no new dependency); and a quota error never falls
  back, because the free GPU time is per-account across Spaces.
  The cloud-mesh record now also sets the job's `mesh` block, so
  the mesh flows into T21.
- WORKSPACE SWITCHER, BACKUP, UPDATE CHECK (T29): File → Open
  workspace switches now (child windows close, the choice is
  remembered); File → Back up workspace zips the jobs, library,
  pictures, meshes, settings, and chat with a manifest — the
  Hugging Face token file is never in a backup, and the backup
  says so. Help → Check for updates reads the latest SKULLPT
  release on GitHub (read-only, 15 s timeout); it never downloads
  anything. CLI: `backup` and `update-check`. `skullpt.__version__`
  is now the single version source ("1.6").
- INGEST .OBJ/.FBX/.STL + PRESERVE MESH DATA (T30): ingest takes
  `.obj` (stdlib parse, groups/objects as parts) and `.stl`
  (binary and ASCII) directly, and `.fbx` through Blender's own
  importer (no hand-rolled binary FBX parser). The source file is
  filed in the workspace's `meshes/` folder and the description
  records it, so a build imports the real mesh; parts carry their
  recorded triangle counts, which the budget gate uses. The
  viewport still draws mesh parts as boxes (the right size — the
  Blender renders show the real mesh).
- BLENDER SCRIPT SPLIT (P3): `generate_script` is now the build
  script (geometry, materials, stats, GLB/LOD/collision, .blend)
  and `generate_render_script` is the render script (opens the
  .blend, sets the engine, renders the cameras). A render-engine
  fallback re-runs renders only, not the whole build. The vision
  loop still re-runs both (its patches change geometry).
- EEVEE PROBE (P4): before a full run with the engine set to auto,
  a 64 px one-cube probe decides whether EEVEE works headless; a
  failed probe goes straight to Cycles instead of burning the
  600 s timeout. The result is remembered in the workspace
  settings and shown in the Settings window. Engine "cycles"
  skips the probe; engine "eevee" tries EEVEE as today.
- Smaller fixes: the run machinery no longer crashes if a run
  record is gone when its thread finishes (a KeyError found by
  the queue tests); the Settings window's render controls and the
  Render window's per-job controls follow the v1.5 identity
  (DESIGN.md unchanged — the new surfaces reuse its components).

## v1.5 — 2026-11-14 — the redesign: five windows, bone and amber, native picker, job management

The redesign report (2026-11-13) and the P1 task list (T8–T20) plus
the viewport/status performance items. The Bench is no longer one
crowded window: it is five windows, one per job, in a Warp-derived
identity documented in DESIGN.md.

- DESIGN.md (R1): the single source of truth for how the Bench
  looks, in the Stitch 9-section format — Overview, Colors,
  Typography, Layout, Elevation and Depth, Shapes, Components,
  Motion, Do's and Don'ts, with the tokens as frontmatter. It
  records the amber honestly: the v1.2 icon was monochrome, so
  v1.5 put the amber crack in the icon first, and the code samples
  the icon's most saturated hex at runtime.
- LUCIDE ICONS VENDORED (R2): 38 SVG files in `skullpt/icons/`
  with the ISC license. Five were renamed upstream; the Bench keeps
  the brief's file names and DESIGN.md records the current Lucide
  sources.
- IDENTITY STYLESHEET (R3): `skullpt/qtdesign.py` holds the
  tokens (canvas `#1a1a1f`, bone `#e8e4d8`, amber `#f5a623`,
  sampled from the icon), builds the one stylesheet (4px buttons,
  6px cards, hairline-only elevation, no drop shadows), loads the
  bundled Inter and JetBrains Mono fonts, and recolors icons to
  bone at load time.
- CONTRAST VALIDATED (R4): all ten text pairs computed with the
  WCAG formula and recorded in DESIGN.md — every pair passes AA,
  the weakest (muted on canvas-soft) at 6.18:1.
- WINDOW SPLIT (R5): Jobs (home — bento cards, chat, status bar),
  Render (viewport full size), Images (native picker), Library,
  Settings, plus a left icon rail, a Help menu, and How to Use.
  Every window remembers its geometry. The main window is 1280x720
  and fits the 1366x768 screen.
- STAGE PILLS (R6): monochrome plus amber only — APPROVED is amber
  fill, BUILDING and CHECKING carry an amber border, FAILED reads
  via text, not red.
- BENTO JOB CARDS (R7): cards with pill, title, summary, and the
  gate button for the state; the selected card gets an amber border.
  Engine, latest-render, and could-not-read tiles fill the grid.
- TOASTS (R8): a small note in the parent window's corner, gone
  after 4 seconds, no animation — run completions and save
  confirmations only.
- VIEWPORT LEGEND, HOVER, TRI-COUNT (R9): the legend states the
  true grid step (span/10) and the axis colors; hovering a part
  shows its name; the tri-count is measured from the last build
  report when there is one, an estimate from the viewport otherwise.
- NATIVE IMAGE PICKER (T8): the web picker is retired as the only
  surface — the Images window shows batches and candidates natively
  with Keep/Reject (reject deletes the file and records the seed)
  and Reroll. The `pick` command still runs the web picker as a
  legacy surface.
- SETTINGS WINDOW (T9): engine status with plain-language fixes
  for each missing piece, the critic-reference toggle, workspace
  choice, and Hugging Face token setup — the token is saved to
  `hf_token.key` in the workspace (mode 0600, gitignored), never
  shown, never in code. The cloud-mesh step reads the token file
  when no environment token is set.
- JOB MANAGEMENT (T10): delete, rename, duplicate, retry from the
  Jobs window and from the command line (`delete`, `rename`,
  `duplicate`, `recover`). Building and checking jobs cannot be
  deleted or renamed. On startup the Bench recovers jobs stranded
  in building or checking by a crash — only when the heavy-job
  lock is not held by a live process.
- PART EDITING AND PICKING (T11): click a part in the viewport to
  select it (ray-cast against the real mesh triangles); the part
  editor changes position, size, material, bevel, and radius. An
  edit snapshots the description first and sends the job back to
  the plan gate for approval.
- ACTIVITY, PROGRESS, CANCEL (T12): the status bar shows the
  running job with a progress bar and a Cancel button; builds,
  image rounds, and cloud meshes report stage progress and can be
  cancelled at stage boundaries (a cancelled build returns the job
  to approved).
- SINGLE INSTANCE, GEOMETRY, HELP (T13): one Bench per workspace
  (a second launch raises the running one); every window remembers
  its size and position; the Help menu opens How to Use, the debug
  report, and About.
- FIT SCREEN, NO EM DASHES, NO AUTO-SELECT, FIRST RUN (T14): the
  main window is 1280x720; no em dash appears in any visible
  string; nothing is selected by default; the first run shows a
  start-here panel with a try-an-example button.
- DEBUG REPORT (T15): the Help menu's Debug report shows versions,
  engine status, free RAM and the floor, startup timings, the
  selected job's state and build summary, and recent runs — with
  tokens scrubbed and no chat transcript. It can be saved or
  copied.
- FILE PICKERS (T16): mesh-from-photo, open-an-asset, and Unreal
  packaging all use the native file picker; no path is ever typed.
- INCREMENTAL REFRESH (T17): job cards update in place across
  refreshes (widget identity preserved); the viewport keeps its
  camera across a job refresh.
- PLANNING OFF THE UI THREAD (T18): drafting a job and the chat
  both run in background runs, so the window stays responsive while
  the planner thinks.
- BUILD REPORT IN THE BENCH (T19): the Report button opens the
  verdict, outputs, machine checks, measured triangles per part,
  critique, and problems for the selected job.
- DEAD SEATS REMOVED (T20): drafter, repairer, and heavy_coder had
  zero callers (heavy_coder had no live wiring at all) — they are
  out of the default seats, with user-defined seats still loadable
  from seats.json. The planner falls back to the local Ollama seat
  when Gemini cannot be reached, and the chat says so when it does.
- PERF: viewport normals are precomputed per mesh, not per
  triangle per frame (P1); scene meshes are cached by description
  hash (P2); the RAM floor adapts to the machine (15% of total
  RAM, at least 1024 MB) and the Bench shows free RAM beside it
  (P6); the workspace state is cached by file signature and only
  re-read when something changed (P7); startup timings are logged
  and shown in the debug report (P8).
- The `bench` command takes no workspace argument any more (the
  Settings choice decides, falling back to the default workspace);
  `run.sh` with no arguments opens the Bench the same way.

## v1.4 — 2026-11-13 — the audit fixes: governor, conversation, budgets, snapshots

The 2026-11-13 audit found three dead paths and a stranded-job trap;
v1.4 fixes all of them, plus the small weaknesses from the same audit
and the installer performance item.

- SECURITY HYGIENE (Joshua's rule, 2026-11-13): sensitive information
  and APIs are never in code. The tree was audited — all keys
  (GEMINI_API_KEY, GROQ_API_KEY, HF_TOKEN) already come from the
  environment only, and no secret was found in any shipped version
  (v0.1–v1.3 all clean). Added `.gitignore` covering `.env` files,
  key/credential files, and local install artifacts, so a secret
  can never be committed by accident. This rides into the release zip.
- GOVERNOR REFUSAL NO LONGER STRANDS JOBS (T1): a build the governor
  refuses (low RAM, another heavy job running) stays approved and the
  refusal is logged as `governor_refused` — it used to be marked
  failed, which stranded it in a state no approval could rescue. New
  `retry`: a failed job returns to approved — the Retry button in the
  Bench (enabled only for failed jobs), the "retry" chat verb, the
  `retry` Bench action, and `python3 -m skullpt retry <workspace>
  <job>`. Retrying clears the recorded failure.
- OPEN CONVERSATION WORKS (T2): the chat's open-conversation path was
  dead — it called `live._require_key`, which did not exist, and
  passed `gemini_text` the whole seats dict plus a `system` kwarg it
  does not take. The key check is now a real environment check on
  the planner seat's key, and the call passes the planner seat dict
  with the workshop context folded into the prompt text. With
  GEMINI_API_KEY set, plain talk answers; without it the chat still
  says so plainly instead of faking a brain.
- ZERO EXPORTERS FAIL LOUDLY (T3): character and project kinds map to
  no exporters, so their builds "succeeded" with zero outputs. Builds
  now fail before the lock is taken (stage `exporters`, plain reason),
  and the machine checks gained an `outputs_present` check — zero
  outputs is never ok.
- ONE BUDGET KEY: `max_tris` (T4): the governor read `max_triangles`
  while the planner, the game-ready gate, and the examples used
  `max_tris`, so the pre-build gate summed zeros and never fired.
  The key is `max_tris` everywhere (`max_triangles` is still honored
  as a legacy alias when `max_tris` is absent), and the gate now
  estimates triangles from the shapes — box 12, cylinder 92, sphere
  528, extrude/lathe/tube from their profiles — over the
  repeat/mirror expansion. The estimate mirrors Blender's base-mesh
  builders exactly, so it is a lower bound: the gate refuses only
  when the build is certainly over budget; the game-ready gate
  enforces the exact count post-build. The tavern-room example now
  uses `max_tris` and its hand-written per-part `triangles` fields
  are gone. (Craft stall estimates 1,356 vs 2,668 real; tavern room
  36 vs a 500,000 budget.)
- DESCRIPTION SNAPSHOTS (T5): approving a job writes
  `description.approved.json`; the vision critic's patches write
  `description.before-vision-patch.json` before the first patch
  lands; cloud-mesh writes `description.before-cloud-mesh.json`
  before overwriting an existing job's description.
- INSTALLER DOWNLOADS RESUME AND VERIFY (T6): the Blender tarball
  and the image model download with `curl -C -` (an interrupted run
  picks up where it left off) and are SHA-256 verified against hashes
  recorded in install.sh (Blender 4.5.9 and LCM_Dreamshaper_v7-f16).
  A file already present with a matching hash is left alone; a hash
  mismatch deletes the file and retries once from scratch, then
  fails with a plain message. The Blender tarball now downloads to a
  persistent cache (`~/.cache/skullpt`) instead of a mktemp dir, so
  resume works across runs. `--with-blender` never downgrades: a
  newer installed Blender is left alone with a plain note.
- `act()` RETURNS `"job"` (T7): approve/build/file/plan/new-example/
  retry all return the job name as a field; the detail-string
  splitting in bench.py and qtbench.py is gone.
- SMALL FIXES: the skull example is gated in code — the Bench never
  offers `examples/skull.description.json` (the file is untouched);
  the chat transcript is saved to the workspace (`chat.jsonl`) and
  survives a restart; library thumbnails use the first render PNG,
  falling back to the SVG mock; jobs and image batches the Bench
  cannot read are listed with their reasons in the UI ("Couldn't
  read") instead of silently vanishing (U32); the governor lock is
  taken atomically via O_EXCL with stale-lock retry, and the RAM
  floor is re-checked between exporters mid-build.
- IMAGE-ENGINE BUILD CAPPED (P5): the stable-diffusion.cpp compile
  runs at `-j2` on machines with 8 GB of RAM or less (a full
  `-j$(nproc)` compile can eat the whole machine); bigger machines
  still use all their cores.
- TESTS: 57 new tests in `tests/test_v14.py` (governor refusal +
  retry, open conversation against a mock Gemini server, zero
  exporters, triangle estimates, snapshots, installer text checks +
  staged installer runs with stub commands, act() job field, skull
  exclusion, chat persistence, thumbnails, skipped entries, lock
  atomicity + re-check, Qt Retry button). The two `max_triangles`
  tests in test_core.py now use `max_tris`.

## v1.3 — 2026-11-12 — no terminal at all: GUI installer, python3-venv self-heal

Joshua's rule: "I should not need to use the terminal at all to run
or install anything period." v1.2's installer still broke it — if
python3-venv was missing it printed an apt command for the user to
type, and the installer itself ran in a terminal window. v1.3 closes
both gaps.

- GUI INSTALLER: `Install-SKULLPT.desktop` is now Terminal=false and
  launches `install.sh --gui`. The install runs behind a progress
  window (per-step percentages), shows an info dialog on success and
  asks "SKULLPT is installed. Open it now?" (yes opens the Bench),
  and shows a plain-language error dialog with the log path on
  failure. All install output is logged to `install.log` in the
  install folder. The dialog tool is the first found in the order
  Cinnamon's own spices probe — xenity, zenity, yad (xenity is
  Mint's maintained Zenity fork; on a fully-updated Mint 22.x it
  may have replaced zenity). If no dialog tool is installed, the
  installer falls back to the terminal installer — the install
  still works and is still logged; that is the documented degraded
  path, not the plan. `install.sh` without flags auto-detects:
  no terminal + a display + a dialog tool means GUI mode.
- PYTHON3-VENV SELF-HEAL: when `python3 -m venv` fails because
  python3-venv is missing, the installer installs that one system
  package itself with ONE pkexec call (a GUI password prompt, no
  terminal) — `apt-get update && DEBIAN_FRONTEND=noninteractive
  apt-get install -y python3.12-venv` — and retries venv creation
  automatically. If the user declines the prompt or apt fails, the
  installer says so in plain language ("SKULLPT needs one system
  package to install — re-run the installer and allow it when
  asked") and the Bench stays unavailable until then; the CLI still
  works. The image-engine build tools (git, cmake, C++ compiler)
  heal the same way, and the Blender / sd.cpp installs to /opt use
  pkexec too. No terminal command appears in any
  user-facing message, and the installer never asks the user to
  type anything.
- NO-TERMINAL AUDIT: every user-facing string in install.sh, run.sh,
  qtbench.py, bench.py, imagegen.py, the README, and the desktop
  files was checked — the install/run path requires no terminal
  command. The Bench's missing-PySide6 error now says to
  double-click Install SKULLPT; the image-engine messages point at
  the installer's image-engine option and the README's install
  options. The README documents the terminal route only in a
  clearly labeled optional subsection ("Terminal reference
  (optional — advanced users)"). The HF_TOKEN setup for the cloud
  mesh step is unchanged (optional feature config, not install/run).
- TEST-FAILURE OUTPUT KEPT: if the install-time test suite reports a
  problem, its full output is now kept as `test-output.log` in the
  SKULLPT folder and the message names it (the old message said
  "see above" while the evidence was deleted — no help at all in
  the GUI installer). The install still completes either way.
- Otherwise v1.2 behavior is kept: private-venv PySide6 install,
  SKULLPT name + `designshell/` compat shim, launcher + icon +
  `skullpt` command, data paths unchanged, cloud mesh step. The
  held governor-refusal fix stays held.

## v1.2 — 2026-11-12 — the installer that actually installs, the SKULLPT name, a real program

v1.1's real-PC verdict: install.sh said "Done" but `./run.sh` failed —
PySide6 was never installed, and the fix it printed (`pip install
PySide6`) fails on Mint's externally-managed Python. The Bench had
never opened on the target PC. v1.2 fixes the cause, renames the
product, and makes it a program you can double-click.

- install.sh now CREATES a private `.venv` in the install folder and
  installs PySide6-Essentials into it (never `--user`, never
  `--break-system-packages` — both are wrong on Mint 3.12). If
  python3-venv is missing, install.sh says so plainly and names the
  fix (`sudo apt install python3.12-venv`); it never runs apt itself.
  run.sh prefers `.venv/bin/python` when it has PySide6, else falls
  back to system python3 — after a plain `./install.sh`, a bare
  `./run.sh` opens the Bench with no extra steps. The dependency
  report shows the PySide6 version honestly. The old "pip install
  PySide6" advice is gone from install.sh and from the Bench's
  error text, and the qtbench docstring no longer claims PySide6 is
  already on the machine.
- RENAME: the product is SKULLPT everywhere user-facing — window
  title, README, CHANGELOG, scripts, Bench, docs. The package is
  now `skullpt/`; a thin `designshell/` shim forwards to it so the
  Forge bridge and old `python3 -m designshell` commands keep
  working. The zip is `skullpt-v1.2.zip`, top-level folder `skullpt/`.
  Data paths are UNCHANGED (`~/design-shell-workspace`,
  `~/design-shell-models/`) so no data is orphaned; the Unreal
  destination is now `/Game/SKULLPT/<slug>/`.
- EXECUTABLE PROGRAM: `Install-SKULLPT.desktop` in the zip root —
  double-click it (right-click → Allow Launching first) and the
  installer runs in a terminal. install.sh writes a `SKULLPT.desktop`
  launcher to the Desktop and `~/.local/share/applications` (absolute
  install path in Exec, no nested quotes), links `~/.local/bin/skullpt`
  to run.sh so `skullpt` works as a command anywhere, and ships an
  original skull-motif SVG icon (`skullpt-icon.svg`).
- sd-cli + image model stay behind `--with-image-engine` (source
  build + 2.1 GB download); the report keeps pointing at the flag.

## v1.1 — 2026-11-12 — the cloud mesh step

Photo → textured 3D mesh, on Hugging Face's free GPU instead of the
PC's (which has no GPU worth the name).

- New module `designshell/cloudmesh.py` (stdlib only): a client for
  the official TRELLIS.2 demo Space (`microsoft/TRELLIS.2`, MIT,
  ZeroGPU) over the Gradio HTTP API — upload, `/preprocess_image`,
  `/image_to_3d`, `/extract_glb`, GLB download. The Space's API
  shape was read from its live `/gradio_api/info` on 2026-11-12;
  the Space ID is one module constant (`SPACE_ID`).
- The GLB lands in the job's folder and the existing ingest step
  derives the job's description from it, so the mesh rides the
  normal approve → build → render path. Without `--job` a new job
  is created; with `--job` the mesh lands in a job still waiting at
  the plan gate (an intake job keeps its reference photo on record).
- CLI: `cloud-mesh <workspace> <photo> [--job <slug>] [--seed N]`.
  Bench: `cloud-mesh` action + chat ("mesh <photo path>",
  "mesh this photo" for the selected job's reference photo). Engine
  status gains an HF-token chip/line in both Benches.
- Auth: `HF_TOKEN` from the environment only, never written to a
  file. No token → plain refusal naming the fix, before any network
  call. Every run discloses first that the photo leaves the machine.
- Quota exhausted → plain "daily free GPU time used up — try again
  tomorrow", job left intact. Space down, timeout, bad image, bad
  GLB back → plain-language errors; the mesh is generated and
  ingested before any job is touched, so a failed run leaves the
  workspace exactly as it was. `/extract_glb` is retried once in the
  same session (the generation is cached per session).
- The cloud step takes no heavy-job lock and checks no RAM floor —
  it loads no local model and is network-bound. The governor floor
  itself is untouched.
- Verified against a local mock Gradio server (20 new tests). No
  call against the real Hugging Face Space has been run from the
  build sandbox — the first real mesh is a real-PC verdict.

## v1.0 — 2026-11-11 — the Bench goes native

The Bench became a native Linux desktop window (Qt/PySide6): project
folders left, a real OpenGL live render viewport in the centre, chat
right. No web tech in the new window; the old web Bench moved to the
`webbench` command. Zip packaging fixed to store file-type bits so
GUI extractors keep the execute bit on the scripts.

## v0.9.1 — 2026-11-11 — launch fix

The web Bench opens the browser for you, and bare `./run.sh` starts
the Bench instead of the one-shot demo.

## v0.9 — 2026-11-11 — the Bench as one window

The web Bench rebuilt three-pane: folders left, Live Render Window
centre, chat right; chat routes to real actions.

## v0.8 — 2026-11-11 — the Bench (web)

First Bench: engine chips, job drafting/from-example, job cards,
reference images, Library, settings — one local web page.

## v0.7 — 2026-11-11 — the image step

Local automated lane (stable-diffusion.cpp + LCM DreamShaper) and a
manual Gemini-app handoff lane; 3 candidates per prompt, the keeper
becomes the job's locked reference; critic-vs-reference toggle.

## v0.6 — 2026-11-11 — "all of it"

Live seats (Gemini planner, Groq text, Gemini vision critic with
patch→rebuild), true shapes in the render window, lathe/tube/bevel,
procedural textures, repeat+mirror, game-ready gate, ingest (.glb /
.blend), photo intake, recipe graduation, Unreal packaging.

## v0.1–v0.5 — 2026-11-10/11 — the skeleton

Description File + plan gate, Live Render Window, Blender making
engine, shapes/materials, install.sh / run.sh.
