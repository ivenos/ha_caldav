# Decisions

Reopen one of these with a case it gets wrong, not with a preference.

| ID | Decision | Status | Date | Source |
|---|---|---|---|---|
| ADR-0001 | No own LLM tools for Assist. Core's calendar and to-do tools and scripts exposed to Assist cover it. | accepted | 2026-11-29 | [#46](https://github.com/ivenos/ha_caldav/issues/46) |
| ADR-0002 | ha_caldav builds on python-caldav and icalendar and doesn't grow its own CalDAV library. Fixes it needs go to those libraries, recurrence logic to ical. | accepted | 2026-11-29 | |
| ADR-0003 | Calendar views ask the server on every read instead of answering from the poll window. | accepted | 2026-11-29 | [#76](https://github.com/ivenos/ha_caldav/issues/76) |
| ADR-0004 | No delayed second read after a write for servers that lag behind. | accepted | 2026-11-29 | [#78](https://github.com/ivenos/ha_caldav/issues/78) |
| ADR-0005 | Action fields are named like those of `todo.add_item` and `todo.update_item`, and the output names `parent_uid`. | accepted | 2026-11-29 | |
| ADR-0006 | Reminders aren't acknowledged or snoozed on the server. | accepted | 2026-11-29 | |
| ADR-0007 | ha_caldav doesn't show or set flags only one client reads, such as pinned or collapsed in Nextcloud Tasks. It keeps them when it edits a to-do. | accepted | 2026-11-29 | |
| ADR-0008 | Diagnostics keep the names and paths of shared and delegated calendars. | accepted | 2026-11-29 | |
| ADR-0009 | `search_events` returns every occurrence in the requested span, without a limit on their number. | accepted | 2026-11-29 | |
| ADR-0010 | The error for a refused password stays "Invalid authentication", without a hint about app passwords. | accepted | 2026-11-29 | |
