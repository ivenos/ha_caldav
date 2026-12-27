# Architecture

Every calendar on the account is polled on its own, and its events and to-dos are read again only if the server reports a change, a new day has begun or the last read is an hour old. Calendar views and searches ask the server directly. Before it changes an entry, ha_caldav checks that nobody else changed it in the meantime.

## Goals

- ha_caldav brings CalDAV to Home Assistant in full: events, to-dos and journal entries, with invitations, free/busy, sharing and delegation where the server offers them.
- It supports the servers and apps people commonly use, listed in [Supported servers, apps and features](supported-servers-apps-and-features.md).

## Non-goals

- Features beyond the data on the server, such as own tools for Assist or a sync with other integrations.
- Other servers and apps, such as Xandikos.

## Decisions

To reopen a decision, describe a concrete case where it causes a problem. Preferring another solution isn't enough.

- No own LLM tools for Assist. Core's calendar and to-do tools and scripts exposed to Assist cover it ([#46](https://github.com/ivenos/ha_caldav/issues/46)).
- ha_caldav builds on [python-caldav](https://github.com/python-caldav/caldav) and [icalendar](https://github.com/PyCalendar/icalendar) and doesn't grow its own CalDAV library. Fixes it needs go to those libraries, recurrence logic to [ical](https://github.com/allenporter/ical).
- Calendar views ask the server on every read instead of answering from the poll window ([#76](https://github.com/ivenos/ha_caldav/issues/76)).
- No delayed second read after a write for servers that lag behind ([#78](https://github.com/ivenos/ha_caldav/issues/78)).
- Action fields are named like those of `todo.add_item` and `todo.update_item`, and the output names `parent_uid`.
- Reminders aren't acknowledged or snoozed on the server.
- When ha_caldav numbers a to-do list anew after a drag, subtasks get a position of their own too, although they then no longer move along with their parent.
- ha_caldav doesn't show or set flags only one client reads, such as pinned or collapsed in [Nextcloud Tasks](https://apps.nextcloud.com/apps/tasks). It keeps them when it edits a to-do.
- Diagnostics keep the names of shared and delegated calendars, and of a calendar path only its last part.
- `search_events` returns every occurrence in the requested span, without a limit on their number.
- The error for a refused password stays "Invalid authentication", without a hint about app passwords.
- ha_caldav doesn't sync lists of the [Local To-do](https://www.home-assistant.io/integrations/local_todo/) integration with the server. A list for both sides is created on the server or with `create_calendar` ([#13](https://github.com/ivenos/ha_caldav/issues/13)).
- When an event or to-do gets a new or changed rule that leaves out its start, such as weekly on Wednesday from a Monday, the start moves to the first date the rule gives instead of staying as an extra date.
- A repeating to-do whose start and due date are on different days counts from its due date when the rule names the day of the due date, as Tasks.org and Nextcloud Tasks count it. RFC 5545 counts from the start, and so does ha_caldav once another app changed or deleted an occurrence.
- ha_caldav stays a custom repository. The HACS default store turned it down because it overlaps with Home Assistant's own CalDAV integration.
- On Nextcloud and Baikal, a calendar that is both shared with the account and delegated to it is listed twice. Recognizing the two as one took more code than the rare setup is worth.
- "This and all future" takes the occurrences of a series by their original date, so an occurrence another app moved before the picked date still goes with it.
