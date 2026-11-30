# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

This project uses [towncrier](https://towncrier.readthedocs.io/). Changes for the
next release live in `changelog.d/`, one file per change. Run `just changelog` to
preview them.

<!-- towncrier release notes start -->

## [0.1.0] - 2026-11-30

### Added

- Your Pi sessions on every machine you own, end to end encrypted over AgentConnect: `/connect` sets a machine up and pairs it with one emoji check; from any device, a live list of every session, a full-screen watch view with prompts, answers, model switching, rename and compaction, starting and resuming Pi on other machines, notifications, offline marks, and removing a lost device, the owner of the groups included. The daemon runs as a systemd user service or a launchd agent, or on its own where Linux has no systemd (containers, cloud VMs).
