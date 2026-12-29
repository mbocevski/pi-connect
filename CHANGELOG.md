# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

This project uses [towncrier](https://towncrier.readthedocs.io/). Changes for the
next release live in `changelog.d/`, one file per change. Run `just changelog` to
preview them.

<!-- towncrier release notes start -->

## [0.2.0] - 2026-12-29

### Changed

- AgentConnect 0.2.3, with its security fixes. It can't read the data of AgentConnect 0.1: upgrade every machine, then pair them again. The old data is kept as agentconnect-0.1 in the state directory.

### Fixed

- Pairing no longer hangs now and then because a message arrived before the machine knew it had joined the group.
- The daemon's tests no longer stop the tmux server they are run from.


## [0.1.1] - 2026-11-30

### Fixed

- A device that was still joining a machine's group when that machine was removed from the fleet leaves the group, instead of keeping the removed machine.
- A device's request to start or resume Pi on another machine starts it once, even when tmux is slow enough that the runtime delivers the request again, and the device gets the answer.


## [0.1.0] - 2026-11-30

### Added

- Your Pi sessions on every machine you own, end to end encrypted over AgentConnect: `/connect` sets a machine up and pairs it with one emoji check; from any device, a live list of every session, a full-screen watch view with prompts, answers, model switching, rename and compaction, starting and resuming Pi on other machines, notifications, offline marks, and removing a lost device, the owner of the groups included. The daemon runs as a systemd user service or a launchd agent, or on its own where Linux has no systemd (containers, cloud VMs).
