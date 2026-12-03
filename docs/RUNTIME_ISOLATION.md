# Hermes and the Kali lab

Hermes owns session history, run state, approvals, and native delegation. The local dashboard submits chat messages directly to Hermes and saves request IDs so that retrying delivery can recover the original run.

Each new project receives its own directory under `/home/kali` in the shared `kali-cli-sandbox` container. JARVIS can verify the container name, hostname, and project folder with the `info` action on `kali_project`. A name already in use is rejected. The owner can delete the project from **Projects**. Deletion erases the project directory, its Hermes conversations and their delegated sessions, and the local activity records. A running turn must finish or be stopped first.

The container and its `kali-cli-sandbox-home` volume outlive individual projects. The dashboard and Hermes mount separate Unix socket directories on the volume. The project service runs Systems as UID 0 and GID 0 inside Kali when JARVIS delegates the assignment. JARVIS and other workers use UID 1000. Hermes binds the prepared assignment to the native child session when it starts. It resolves project-relative paths without following symlinks outside the directory. Hermes obtains the project identity from the calling native session or the delegated worker’s parent session.

Agents can list, read and write text files and create subdirectories. Allowed commands include `pwd`, `id`, `whoami`, `uname`, `date`, `ls`, `wc`, `sha256sum`, `head`, `tail` and `sort`. Fixed diagnostics include `hostname`, `df -h`, `free -h`, `curl --version`, `python3 --version`, and `dpkg-query -W curl`. Hermes can also run three-packet ping, traceroute, and DNS checks for individual hosts named in the project conversation. **Lab activity** shows the command, destination, output and exit status. The Kali container retains its existing network configuration.

The right-hand **Agents** drawer shows JARVIS and the standing employees hired through Hermes. It opens by default on desktop. On phones, use the sidebar button at the upper right. Select a portrait for current work, recent activity and assignments. In a project, the terminal button on each employee's portrait opens their recorded commands and output.

Systems can refresh the configured Kali APT indexes and upgrade the installed packages as UID 0 inside the lab. JARVIS prepares the assignment and delegates it to Systems. Its `kali_maintenance` tool records the upgrade, dependency check, dpkg audit, and remaining upgrades in project activity. The job continues if the chat disconnects. Files and directories created by Systems are group-accessible to its project coworkers.

The deployment entry point is `deploy/start.sh`. The dashboard listens on `127.0.0.1:8765`. The user service `jarvis-hermes-lab.service` reconnects the filesystem service after a lab restart. The `jarvis-codex-login.timer` service maintains the enrolled provider login.
