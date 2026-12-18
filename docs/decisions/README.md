# Decisions

Reopen one of these with a case it gets wrong, not with a preference.

| ID | Decision |
|---|---|
| ADR-0001 | [Supported servers, apps and features](0001-supported-servers-apps-and-features.md) |
| ADR-0002 | No own LLM tools for Assist. Core's calendar and to-do tools and scripts exposed to Assist cover it ([#46](https://github.com/ivenos/ha_caldav/issues/46)). |
| ADR-0003 | ha_caldav builds on [python-caldav](https://github.com/python-caldav/caldav) and [icalendar](https://github.com/PyCalendar/icalendar) and doesn't grow its own CalDAV library. Fixes it needs go to those libraries, recurrence logic to [ical](https://github.com/allenporter/ical). |
| ADR-0004 | Calendar views ask the server on every read instead of answering from the poll window ([#76](https://github.com/ivenos/ha_caldav/issues/76)). |
| ADR-0005 | No delayed second read after a write for servers that lag behind ([#78](https://github.com/ivenos/ha_caldav/issues/78)). |
| ADR-0006 | Action fields are named like those of `todo.add_item` and `todo.update_item`, and the output names `parent_uid`. |
| ADR-0007 | Reminders aren't acknowledged or snoozed on the server. |
| ADR-0008 | ha_caldav doesn't show or set flags only one client reads, such as pinned or collapsed in [Nextcloud Tasks](https://apps.nextcloud.com/apps/tasks). It keeps them when it edits a to-do. |
| ADR-0009 | Diagnostics keep the names and paths of shared and delegated calendars. |
| ADR-0010 | `search_events` returns every occurrence in the requested span, without a limit on their number. |
| ADR-0011 | The error for a refused password stays "Invalid authentication", without a hint about app passwords. |
| ADR-0012 | ha_caldav doesn't sync lists of the [Local To-do](https://www.home-assistant.io/integrations/local_todo/) integration with the server. A list for both sides is created on the server or with `create_calendar` ([#13](https://github.com/ivenos/ha_caldav/issues/13)). |
| ADR-0013 | When an event or to-do gets a new or changed rule that leaves out its start, such as weekly on Wednesday from a Monday, the start moves to the first date the rule gives instead of staying as an extra date. |
| ADR-0014 | "This and all future" takes the occurrences of a series by their original date, so an occurrence another app moved before the picked date still goes with it. |
