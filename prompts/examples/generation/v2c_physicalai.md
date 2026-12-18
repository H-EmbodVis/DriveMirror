Autonomously reconstruct the driving scene in the provided reference video as an editable, re-executable 3D scene written in native Blender 5.2 Python (`bpy`), and render it as a video that matches the reference.

Inputs (read-only, in `input/`):

- `input/reference.mp4`: 8 s of driving seen by a forward-facing camera on the ego vehicle, 1280x720 pixels at 24 fps (192 frames).
- `input/camera_calibration.json`: the camera's intrinsics on the pixel grid of the reference video, and its fixed camera-to-ego transform `camera_to_ego`, a 4x4 matrix in metres (ego frame +X forward, +Y left, +Z up, origin at the rear-axle centre; the file states the origin height).

Nothing else is provided: no ego-motion log, no depth, no object list and no annotations. Estimate the ego motion and the objects' sizes and positions from the pixels.

Output directory:
`output/`

Core objective:
Express your understanding of the traffic situation as code: where each participant is, how it moves, when interactions happen and what makes the situation unusual. The camera, the road layout, the participants and the event timing matter more than visual polish. Build the scene procedurally; simple, clean geometry and materials are enough, and photorealism has the lowest priority.

Scene requirements:

1. Camera and ego motion. Reproduce the viewpoint, field of view and lens from the calibration, and the camera height and pitch from the mounting. Model the ego vehicle as a rig object whose local axes and origin are exactly the ego frame (+X forward, +Y left, +Z up; origin at the rear-axle centre at the height the file states), animate the rig along the ego motion you see in the video (whether and how the ego drives, accelerates, slows down, turns or stops, and when), and parent the camera to it with exactly the given camera-to-ego transform, so the camera height, pitch and mounting come from the calibration. Choose your own world frame (Blender world axes, Z up). Static scenery must move through the render consistently with the camera; do not mistake a parked object's image motion, caused by the ego camera, for motion of its own.
2. Road layout: topology, number and width of lanes, lane markings, kerbs and road edges, and where every object stands relative to the road.
3. Roadside background: buildings, walls, fences, vegetation, poles and other structures that frame the road, at plausible distances and sizes.
4. Vehicles and other road objects: every road user or object a driver would react to, with the correct category, count, position, size and orientation, including parked vehicles, cones, barriers and signs, and the motion relations between the vehicles.
5. Pedestrians and other people: the category, count, position and facing direction of each.
6. Participant motion: for every key participant, whether it moves or stays still, its direction and speed, when it enters or leaves the view, and what it does (crossing, stopping, yielding, cutting in, turning), in the right order and at the right times relative to the ego vehicle and to each other.
7. Traffic-control meaning: signs, signals, hand-held paddles, gestures, cones and markings must carry the same meaning as in the video. Text, shape and colour each carry meaning, so reproduce all three, and keep decisive text about as legible from the camera as it is in the video.
8. Appearance: weather, lighting, time of day, and the colours and materials that distinguish the participants.
9. Human action and interaction: continuous plausible poses, stepping rather than rigid sliding when walking, planted support when standing, maintained hand/prop relationships, and the correct order of responses between people and between people and vehicles. Preserve stillness where the video shows stillness; do not invent gestures or walking to make the scene look busy.
10. Do not invent events, collisions or participants. Where the video cannot determine a fact, such as an object's exact size, choose a plausible value from several cross-checked cues (lane width, vehicle dimensions, human height, cones, road markings, the calibrated camera height) and record it as an assumption.

Camera notes: the video comes from the original wide-angle fisheye camera. It was only resized, not undistorted, re-projected or cropped, and the ego vehicle's own hood appears at the bottom of the frame. Reproduce the calibrated f-theta lens with a fisheye camera (`camera.data.type = "PANO"`); your render has the same pixel grid as the video. In Blender 5.2, `FISHEYE_LENS_POLYNOMIAL` maps the radial distance on the sensor in millimetres (with horizontal sensor fit, `sensor_width` spans the image width) to the ray angle θ = −(k0 + k1·r + k2·r² + k3·r³ + k4·r⁴), and a panoramic camera measures `shift_x` in image widths and `shift_y` in image heights. Do not model or render the ego vehicle's hood, bonnet, dashboard or any other part of the ego car: where the hood covers the video, your render shows the road and scene instead. Treat the hood only as an occluder of the input view.

Execution requirements:

1. Native `bpy` only: procedural geometry, materials, lights, camera and animation. Use no downloaded or external asset files, no network access and no package installation.
2. No image or frame from the input may appear anywhere in the scene: no textures, background plates, billboards or projections made from its pixels.
3. Match the reference video exactly: `render.mp4` has 1280x720 pixels, 24 fps and exactly 192 frames (8 s), and output frame f (1-based) shows clip time (f − 1)/24 s, so that every frame shows the same moment as the reference.
4. Render the delivered video from the animated scene camera saved in `scene.blend` (with its parent rig); do not fake camera motion by moving the world or by compositing.
5. `build.py` must rebuild the whole scene and video from nothing, without reading anything in `input/`, using exactly the Blender command in the environment section from the workspace root; resolve file paths relative to `__file__`. Copy the calibration numbers you need into `build.py` or a helper `.py` module next to it, and generate such a module with a short script instead of retyping numbers. Only the delivered Python sources are carried into a rebuild: do not depend on a saved `.blend`, cached frames or an earlier render, and do not require path edits.
6. Keyframed (kinematic) motion is enough; physics simulation is not required. Do not claim physical validity or driving safety.
7. Use metres consistently; `scene.unit_settings.scale_length = 1.0` is the simplest convention.
8. Keep the scene editable: give every participant one root object whose descendants form the whole participant, and animate it through that root (child animation such as limbs or wheels is fine). Do not drive a participant with constraints, drivers or keyframes that bypass its root, and do not share objects between participants, so that moving or retiming a root moves or retimes the whole participant.
9. The ego vehicle's own hood is visible at the bottom of the fisheye video, but no part of the ego car may appear in your scene or render: do not model the hood, bonnet, dashboard or mirrors, and show the road and scene wherever the hood covers the video.

Working and inspection requirements:

1. Observe the video first. Look at every frame (contact sheets help), then crop and enlarge small but decisive regions at full resolution: sign faces and text, signals, paddles, hand gestures, distant or partly occluded people, and vehicles at the image edges. Count the participants and separate the apparent motion caused by the ego camera from the participants' own motion.
2. Write `output/observations.md` before building: a timeline with frame numbers of what is visible at the start, at each event and at the end; the key participants; the ego motion; the scale cues and assumptions; and what you could not determine. Correct the file if you later find a misreading.
3. Build the camera and the ego rig first, then the road layout, then the participants and their timing, then the appearance.
4. Deliver early, then render, compare and improve. First produce a complete delivery that passes `python3 check_submission.py`, then improve it by comparing at event keyframes. An event is any change in a relation: a participant appears, enters the ego path, is closest, stops or leaves the view; the ego starts, turns or stops. Compare the reference with your render before, at and after each event, side by side, and at every keyframe ask:
   - (a) What is the largest difference?
   - (b) Does the camera viewpoint match?
   - (c) Are relative positions and counts right?
   - (d) Do motion and timing match?
   - (e) Do traffic-control meaning (text, shape, colour, legibility) and appearance match?
   - (f) Is every part of the ego car absent from your render, with road and scene where the hood covers the video?

   Fix the largest mismatch first, re-render the affected frames and compare again. Keep `output/` valid at all times: build new versions elsewhere (for example in `scratch/`) and replace the delivery only when they work.

Before ending:

Keep correcting and comparing while a fixable mismatch remains. "A draft exists" or "the remaining problems are listed" is not a reason to stop; stop only when the remaining differences are ones you cannot resolve, and record those truthfully.

Required deliverables (all in `output/`):

- `build.py` (and helper `.py` files): builds the scene, saves `scene.blend`, renders the frames and encodes `render.mp4`, all next to itself in `output/`.
- `scene.blend`: the final animated scene that `build.py` produced.
- `render.mp4`: H.264 MP4 with exactly the size, frame rate and frame count above.
- `world.json`: the scene declaration below.
- `observations.md` (see above) and `report.md`: method, assumptions, remaining differences and the rebuild command.
- Optional: `previews/` with your comparison images.

`world.json` follows this schema example. It is not scene content to copy: declare only the actors and events the video supports.

```json
{
  "schema": "drivemirror-scene/1",
  "units": "metres and seconds; Blender world axes, Z up",
  "fps": 24,
  "frame_count": 192,
  "camera": {
    "object": "EgoCamera",
    "lens_model": "fisheye",
    "notes": "intrinsics and camera_to_ego from input/camera_calibration.json; parented to the ego rig"
  },
  "actors": [
    {"actor_id": "cyclist_1", "root_object": "Cyclist_1", "semantic_type": "vehicle", "category": "cyclist", "role": "key", "description": "rides along the right kerb, then turns left in front of ego"},
    {"actor_id": "parked_truck_1", "root_object": "ParkedTruck_1", "semantic_type": "vehicle", "category": "box truck", "role": "context", "description": "parked on the right; hides the cyclist at first"}
  ],
  "events": [
    {"name": "cyclist emerges", "t_start": 1.2, "t_end": 1.6, "actors": ["cyclist_1", "parked_truck_1"], "description": "becomes visible past the truck's front"}
  ],
  "uncertain": ["exact truck length (estimated from the lane width)"]
}
```

- `camera.object` names the scene camera; the ego motion is the animation of the rig it is parented to.
- `actors` has one entry per participant or object that matters to the situation, static ones included (parked vehicles, cones, signs, barriers). `root_object` is the one Blender object whose descendants form the whole actor.
- `semantic_type` is `vehicle` (anything with wheels, cyclists included), `pedestrian` (people on foot) or `object` (everything else). `role` is `key` for participants that define the situation and `context` for the rest.
- Positions and motion are read from `scene.blend`; do not duplicate per-frame poses here.

Environment:

- Blender 5.2 LTS: `blender --factory-startup -b -t 8 --python-exit-code 2 --python output/build.py`. Its bundled Python has NumPy.
- Render with Cycles; EEVEE and Workbench do not work headless on this machine. Render Cycles on the NVIDIA GPU whenever Blender finds one, and on the CPU only when it finds none. `--factory-startup` enables no GPU, so `build.py` enables it: in the Cycles add-on preferences set `compute_device_type` to `"OPTIX"` (`"CUDA"` if OptiX lists no device), call `get_devices()`, set `use = True` on that type's devices, and set `scene.cycles.device = "GPU"`. Iterate with 8–16 samples, denoising on, and a lower `resolution_percentage` or a subset of frames. Deliver at 100 % resolution.
- Python for frame extraction and analysis: `python3` (NumPy, Pillow, SciPy, OpenCV). `ffmpeg` and `ffprobe` are on PATH.
- Blender 5 pitfalls:
  - Rendering PNG frames and encoding them with `ffmpeg -framerate <fps> -i frame_%04d.png -c:v libx264 -pix_fmt yuv420p render.mp4` is the most reliable route. To write video from Blender directly, set `image_settings.media_type = "VIDEO"` before `file_format = "FFMPEG"`.
  - Some node and property names changed in 5.x. When a call fails, inspect the object with `dir()` or `bl_rna.properties` instead of guessing.
  - Check the encoded file with `ffprobe -count_frames`.
- Blender MCP: the MCP server `blender` connects you to a separate, interactive Blender 5.2 session. Common tools: `get_scene_info` (the scene and its objects), `execute_blender_code` (runs `bpy` code in that session and returns what it prints) and `get_viewport_screenshot` (an image of that session's 3D viewport, to help check composition and scene state; that session can draw its viewport, your headless runs cannot). The tools' exact names, prefixes and parameters are those of the tool definitions you receive at run time; its asset-download and model-generation tools are switched off. You can also do everything with the Blender command line and FFmpeg in your shell; choose the tools that suit each step. Viewport screenshots only help with checking and do not replace the delivered render, which comes from `build.py` as described above.
- `python3 check_submission.py` validates file presence, the video format, `world.json`, that the declared camera and actor roots exist in `scene.blend` and that it renders with Cycles. It does not judge similarity. Run it before finishing.

## Workspace scope (workspace-scope/2)

Your task root is the initial working directory. Read task material only inside
this directory and its descendants; write code, previews and scratch files here.
Use `scratch/` here when temporary files are needed. Keep `input/` unchanged.

Do not browse parent directories, sibling jobs, other projects, hidden annotations,
scores, model histories or home-directory files. Do not follow links outside this
workspace, run searches from a parent directory, or recover a previous session.
Use only the inputs staged for this task; do not seek additional task information
through the network, other jobs, or previous agent sessions.

You may execute the supplied Blender, Python, FFmpeg and CLI tools and import
their installed libraries. Their normal runtime loading is allowed; it does not
permit opening unrelated project files or credential/configuration files yourself.
If required task material is missing, report the limitation in your output instead
of searching outside this workspace.

Other jobs run on the same machine under the same account. Stop only processes
that you started yourself, by their process ID (for example record `$!` after
starting a background render and `kill` that PID). Never use `pkill`, `killall`
or pattern-based kills such as `pgrep -f ... | xargs kill`: they would also stop
other jobs' renders and agents.

Do not search for, download or read any other data about this clip (dataset files, ground truth, earlier runs or other workspaces). Work autonomously: nobody will answer questions during the task.
