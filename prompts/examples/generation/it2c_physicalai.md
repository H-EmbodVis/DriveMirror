Autonomously reconstruct the driving scene described by the provided text, starting from the provided first frame and following the provided ego trajectory, as an editable, re-executable 3D scene written in native Blender 5.2 Python (`bpy`), and render it as a video.

Inputs (read-only, in `input/`):

- `input/first_frame.png`: the scene at time 0 (output frame 1), 1280x720 pixels, taken by a forward-facing camera on the ego vehicle.
- `input/description.md`: the written description of the whole 8 s scene, including what happens and when.
- `input/camera_calibration.json`: the camera's intrinsics on the pixel grid of the first frame, and its fixed camera-to-ego transform `camera_to_ego`, a 4x4 matrix in metres (ego frame +X forward, +Y left, +Z up, origin at the rear-axle centre; the file states the origin height).
- `input/ego_trajectory.json`: the ego vehicle's position and orientation sampled at 2 Hz (one pose every 0.5 seconds). `ego_matrix_world` contains 4x4 ego-to-world matrices for column vectors at `times_seconds`; positions are in metres and times are seconds from the first frame. The file defines the world frame and the same ego frame as the calibration. Its `fps` and sample count describe the trajectory input, not the output video. The terminal pose supports interpolation through the last output frame; it does not add a rendered frame.

No video, depth, object list or other annotations are provided. Take the ego motion from the supplied trajectory, the events and other participants' motion from the text, and the objects' sizes and positions from the text and the first frame. If the text conflicts with the supplied ego poses, keep the trajectory and record the discrepancy.

Output directory:
`output/`

Core objective:
Express the described traffic situation as code: where each participant is, how it moves, when interactions happen and what makes the situation unusual. The first frame fixes what the scene looks like at time 0 (road layout, participants and their positions, sizes, colours, signs, lighting and weather); the text states the traffic requirements over the whole clip (counts, relative positions, other participants' motions, the order and timing of events), and the supplied trajectory fixes the ego vehicle's position and orientation. What the first frame shows counts as given input, not as an assumption or an invention. The camera, the road layout, the participants and the event timing matter more than visual polish. Build the scene procedurally; simple, clean geometry and materials are enough, and photorealism has the lowest priority.

Scene requirements:

1. Camera and ego motion. Reproduce the viewpoint, field of view and lens from the calibration, and the camera height and pitch from the mounting. Model the ego vehicle as a rig object whose local axes and origin are exactly the ego frame (+X forward, +Y left, +Z up; origin at the rear-axle centre at the height the file states). Animate the rig with the supplied `ego_matrix_world` at `times_seconds`, preserving position, orientation (including pitch and roll), scale and timing. Use the trajectory's Z-up world frame and parent the camera to the rig with exactly `camera_to_ego`, so the camera world pose is `ego_matrix_world @ camera_to_ego`. At each output frame's time, interpolate translation linearly and orientation with quaternion SLERP between the surrounding 2 Hz poses; preserve the supplied poses at their timestamps and do not extrapolate. Keep the output frame rate specified below, independently of the 2 Hz input rate. Static scenery must move through the render consistently with the camera.
2. Road layout: topology, number and width of lanes, lane markings, kerbs and road edges, and where every object stands relative to the road.
3. Roadside background: buildings, walls, fences, vegetation, poles and other structures that frame the road, at plausible distances and sizes.
4. Vehicles and other road objects: every road user or object the text mentions or the first frame shows, with the correct category, count, position, size and orientation, including parked vehicles, cones, barriers and signs, and the motion relations between the vehicles.
5. Pedestrians and other people: the category, count, position and facing direction of each.
6. Participant motion: for every key participant, whether it moves or stays still, its direction and speed, when it enters or leaves the view, and what it does (crossing, stopping, yielding, cutting in, turning), in the order and at the times the text gives, relative to the ego vehicle and to each other.
7. Traffic-control meaning: signs, signals, hand-held paddles, gestures, cones and markings must carry the meaning the text and the first frame give. Text, shape and colour each carry meaning, so reproduce all three, and keep decisive text legible from the camera.
8. Appearance: weather, lighting, time of day, and the colours and materials that distinguish the participants.
9. Human action and interaction: continuous plausible poses, stepping rather than rigid sliding when walking, planted support when standing, maintained hand/prop relationships, and the correct order of responses between people and between people and vehicles. Keep people still where the text describes stillness; do not invent gestures or walking to make the scene look busy.
10. Realise every stated condition, including counts, relative positions and order. Do not add events, collisions or participants that neither the text nor the first frame implies. Where both are silent, choose plausible defaults, cross-checking scale cues (lane width, vehicle dimensions, human height, cones, road markings, the calibrated camera height), and record them as assumptions.

Camera notes: the first frame comes from the original wide-angle fisheye camera. It was only resized, not undistorted, re-projected or cropped, so straight lane lines, kerbs, poles and building edges bend more strongly towards the image border, and the ego vehicle's own hood appears at the bottom of the frame. Reproduce the calibrated f-theta lens with a fisheye camera (`camera.data.type = "PANO"`); your render has the same pixel grid as the first frame. In Blender 5.2, `FISHEYE_LENS_POLYNOMIAL` maps the radial distance on the sensor in millimetres (with horizontal sensor fit, `sensor_width` spans the image width) to the ray angle θ = −(k0 + k1·r + k2·r² + k3·r³ + k4·r⁴), and a panoramic camera measures `shift_x` in image widths and `shift_y` in image heights. Where the description mentions the fisheye look or the hood, it describes the camera, not the scene. Do not model or render the ego vehicle's hood, bonnet, dashboard or any other part of the ego car: where the hood covers the first frame, your render shows the road and scene instead. Treat the hood only as an occluder of the first frame.

Execution requirements:

1. Native `bpy` only: procedural geometry, materials, lights, camera and animation. Use no downloaded or external asset files, no network access and no package installation.
2. The first frame is visual evidence only: none of its pixels may appear anywhere in the scene (no textures, background plates, billboards or projections).
3. Output format: `render.mp4` has 1280x720 pixels (the size of the first frame), 24 fps and exactly 192 frames (8 s), and output frame f (1-based) shows clip time (f − 1)/24 s; frame 1 shows the moment of the first frame.
4. Render the delivered video from the animated scene camera saved in `scene.blend` (with its parent rig); do not fake camera motion by moving the world or by compositing.
5. `build.py` must rebuild the whole scene and video from nothing, without reading anything in `input/`, using exactly the Blender command in the environment section from the workspace root; resolve file paths relative to `__file__`. Copy the calibration and ego-trajectory numbers you need into `build.py` or a helper `.py` module next to it, and generate such a module with a short script instead of retyping numbers. Only the delivered Python sources are carried into a rebuild: do not depend on a saved `.blend`, cached frames or an earlier render, and do not require path edits.
6. Keyframed (kinematic) motion is enough; physics simulation is not required. Do not claim physical validity or driving safety.
7. Use metres consistently; `scene.unit_settings.scale_length = 1.0` is the simplest convention.
8. Keep the scene editable: give every participant one root object whose descendants form the whole participant, and animate it through that root (child animation such as limbs or wheels is fine). Do not drive a participant with constraints, drivers or keyframes that bypass its root, and do not share objects between participants, so that moving or retiming a root moves or retimes the whole participant.
9. The ego vehicle's own hood is visible at the bottom of the fisheye first frame, but no part of the ego car may appear in your scene or render: do not model the hood, bonnet, dashboard or mirrors, and show the road and scene wherever the hood covers the first frame.

Working and inspection requirements:

1. Read the inputs first. Read the calibration and ego trajectory, including their coordinate and time conventions. Read the whole description, and inspect the first frame at full resolution, cropping and enlarging small but decisive regions: sign faces and text, signals, distant or partly occluded people, and vehicles at the image edges.
2. Write `output/observations.md` before building: every stated requirement (participants, positions, motions, order and timing, camera, appearance) and how you will satisfy it, how the rig follows the supplied trajectory, what the first frame shows at time 0, the scale cues and assumptions, and what the inputs leave unspecified. Correct the file if you later find a misreading.
3. Build the camera and the ego rig first, then the road layout, then the participants and their timing, then the appearance.
4. Deliver early, then compare, correct and improve. First produce a complete delivery that passes `python3 check_submission.py`, then improve it: put your render's first frame side by side with `input/first_frame.png` and match the viewpoint, the layout, the participants' positions, sizes and orientations, and the appearance. Then render the times the text gives for its events (before, at and after each one) and check every stated requirement there. At every check ask:
   - (a) What is the largest difference from the inputs?
   - (b) Does the camera viewpoint match the first frame?
   - (c) Are relative positions and counts right?
   - (d) Does ego motion follow the supplied trajectory, and do other participants' motion, order and timing follow the text?
   - (e) Do traffic-control meaning (text, shape, colour, legibility) and appearance match?
   - (f) Is every part of the ego car absent from your render, with road and scene where the hood covers the first frame?

   Fix the largest mismatch first, re-render the affected frames and check again. Keep `output/` valid at all times: build new versions elsewhere (for example in `scratch/`) and replace the delivery only when they work.

Before ending:

Keep correcting and checking while a fixable mismatch remains. "A draft exists" or "the remaining problems are listed" is not a reason to stop; stop only when the remaining differences are ones you cannot resolve, and record those truthfully.

Required deliverables (all in `output/`):

- `build.py` (and helper `.py` files): builds the scene, saves `scene.blend`, renders the frames and encodes `render.mp4`, all next to itself in `output/`.
- `scene.blend`: the final animated scene that `build.py` produced.
- `render.mp4`: H.264 MP4 with exactly the size, frame rate and frame count above.
- `world.json`: the scene declaration below.
- `observations.md` (see above) and `report.md`: method, assumptions, remaining differences and the rebuild command.
- Optional: `previews/` with your comparison images.

`world.json` follows this schema example. It is not scene content to copy: declare only the actors and events the inputs support.

```json
{
  "schema": "drivemirror-scene/1",
  "units": "metres and seconds; Blender world axes, Z up",
  "fps": 24,
  "frame_count": 192,
  "camera": {
    "object": "EgoCamera",
    "lens_model": "fisheye",
    "notes": "intrinsics and camera_to_ego from input/camera_calibration.json; parented to the rig following input/ego_trajectory.json"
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

- `camera.object` names the scene camera; the ego motion is the rig animation defined by the supplied ego trajectory.
- `actors` has one entry per participant or object that matters to the situation, static ones included (parked vehicles, cones, signs, barriers). `root_object` is the one Blender object whose descendants form the whole actor.
- `semantic_type` is `vehicle` (anything with wheels, cyclists included), `pedestrian` (people on foot) or `object` (everything else). `role` is `key` for participants that define the situation and `context` for the rest.
- Positions and motion are read from `scene.blend`; do not duplicate per-frame poses here.

Environment:

- Blender 5.2 LTS: `blender --factory-startup -b -t 8 --python-exit-code 2 --python output/build.py`. Its bundled Python has NumPy.
- Render with Cycles; EEVEE and Workbench do not work headless on this machine. Render Cycles on the NVIDIA GPU whenever Blender finds one, and on the CPU only when it finds none. `--factory-startup` enables no GPU, so `build.py` enables it: in the Cycles add-on preferences set `compute_device_type` to `"OPTIX"` (`"CUDA"` if OptiX lists no device), call `get_devices()`, set `use = True` on that type's devices, and set `scene.cycles.device = "GPU"`. Iterate with 8–16 samples, denoising on, and a lower `resolution_percentage` or a subset of frames. Deliver at 100 % resolution.
- Python for image analysis: `python3` (NumPy, Pillow, SciPy, OpenCV). `ffmpeg` and `ffprobe` are on PATH.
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

Do not search for, download or read any other data about this scene (dataset files, ground truth, earlier runs or other workspaces). Work autonomously: nobody will answer questions during the task.
