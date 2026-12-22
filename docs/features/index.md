# Cleave — Feature Tracker

> Track all features, their status, and link to detailed specs.
> Statuses: **Planned** | **In Progress** | **Implemented** | **Dropped**

| # | Feature | Status | Description |
|---|---------|--------|-------------|
| 22 | [Skill flow](../skill-flow.md) | Implemented | One `claude` session per ticket runs a skill, Cleave's own or the repo's; Cleave relays its questions to Telegram, runs its gates, pushes and opens the PR |
| 4 | [Configuration Cascade](configuration-cascade.md) | Implemented | 3-level config hierarchy with VCS/CI/tracker provider abstraction and helper script paths |
| 5 | [Jira Integration](jira-integration.md) | Implemented | Poll tickets with AND semantics on trigger_labels, sync status, transition on completion |
| 6 | [GitHub Integration](github-integration.md) | Implemented | Branch creation, PR management, review handling (no auto-merge) |
| 12 | [GitLab Integration](gitlab-integration.md) | In Progress | MR creation, comment fetching/resolving via GitLab API; adapter package scaffolded (Task 1) |
| 13 | [Jenkins Integration](jenkins-integration.md) | Planned | Build status and failure log retrieval from Jenkins |
| 21 | [Trello Integration](trello-integration.md) | In Progress | Poll Trello cards by trigger label, transition between lists, post comments; fuzzy list autodetect helper |
| 14 | [CLI Entry Point](cli-entry-point.md) | Implemented | CLI argument parsing, startup diagnostics, and version logging |
| 15 | [Project Setup Agent (Atlas)](project-setup-agent.md) | Implemented | BMAD-style agent that onboards new projects with guided Q&A, credential validation, and YAML config generation; production atlas wired into dashboard |
| 20 | [Multi-Stack Support](multi-stack-support.md) | Dropped | Planned against the staged orchestrator's Gradle recovery, which is deleted with the staged flow; the skill flow runs each repo's own gate commands |
| 23 | [Organizations](organizations.md) | Implemented | A project is an organization: forge and CI credentials given once in `project.yaml`, a label-free mode for Jira (no label written, tickets taken from Unsorted), and a dashboard tree of organizations and repos |

