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
