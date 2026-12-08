# JARVIS command center

JARVIS is the master orchestrator for direct chat, General conversations, and projects. The dashboard sends turns to the native Hermes gateway. Hermes owns the session, runs, approvals, and delegation. The dashboard stores request receipts so a retried message can recover its original run.

## Start the dashboard

On the configured Linux host, run the following command from the repository root.

```sh
./deploy/start.sh
```

Open <http://localhost:8765/hud/> and unlock the dashboard with the local `JARVIS_HUD_TOKEN` from `deploy/.env`. The dashboard binds to loopback. For access over SSH, forward local port 8765 to port 8765 on the host.

Select **Projects** in the left sidebar to open a project folder. Hover over a project or focus its row to find the conversation and delete actions. **Chat**, **General**, and other conversations appear below the projects. The left-hand **Agents** panel shows the team in general views and the deployed agents with their live status in a project. [Runtime and project storage](RUNTIME_ISOLATION.md)

## JARVIS operating instructions

The deployment installs the master prompt as `.runtime/hermes/SOUL.md`. Direct, General, and project conversations use this profile. Project turns also receive their workspace instructions. Agent roles and handoffs operate within the tools and permissions Hermes exposes. [Master orchestrator system prompt](../deploy/hermes.SOUL.md)

Startup activates a changed policy once. To apply an edit to the running Hermes profile, run this command from the repository root.

```sh
python3 deploy/init.py --refresh-prompt
```

New sessions load the policy at creation. Continuing sessions rebuild their cached instructions on their next turn, keeping the same conversation and history. Reapplying the same policy skips the refresh.
