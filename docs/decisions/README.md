# Decisions

Reopen one of these with a case it gets wrong, not with a preference.

| ID | Decision | Date | Source |
|---|---|---|---|
| ADR-0001 | No own LLM tools for Assist. Core's calendar and to-do tools and scripts exposed to Assist cover it. | 2026-11-29 | [#46](https://github.com/ivenos/ha_caldav/issues/46) |
| ADR-0002 | ha_caldav builds on [python-caldav](https://github.com/python-caldav/caldav) and [icalendar](https://github.com/PyCalendar/icalendar) and doesn't grow its own CalDAV library. Fixes it needs go to those libraries, recurrence logic to [ical](https://github.com/allenporter/ical). | 2026-11-29 | |
| ADR-0003 | Calendar views ask the server on every read instead of answering from the poll window. | 2026-11-29 | [#76](https://github.com/ivenos/ha_caldav/issues/76) |
| ADR-0004 | No delayed second read after a write for servers that lag behind. | 2026-11-29 | [#78](https://github.com/ivenos/ha_caldav/issues/78) |
| ADR-0005 | Action fields are named like those of `todo.add_item` and `todo.update_item`, and the output names `parent_uid`. | 2026-11-29 | |
| ADR-0006 | Reminders aren't acknowledged or snoozed on the server. | 2026-11-29 | |
| ADR-0007 | ha_caldav doesn't show or set flags only one client reads, such as pinned or collapsed in [Nextcloud Tasks](https://apps.nextcloud.com/apps/tasks). It keeps them when it edits a to-do. | 2026-11-29 | |
| ADR-0008 | Diagnostics keep the names and paths of shared and delegated calendars. | 2026-11-29 | |
| ADR-0009 | `search_events` returns every occurrence in the requested span, without a limit on their number. | 2026-11-29 | |
| ADR-0010 | The error for a refused password stays "Invalid authentication", without a hint about app passwords. | 2026-11-29 | |
| ADR-0011 | ha_caldav doesn't sync lists of the [Local To-do](https://www.home-assistant.io/integrations/local_todo/) integration with the server. A list for both sides is created on the server or with `create_calendar`. | 2026-12-11 | [#13](https://github.com/ivenos/ha_caldav/issues/13) |
