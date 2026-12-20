<div align="center">

<img alt="CalDAV Complete" src="https://raw.githubusercontent.com/ivenos/ha_caldav/main/.github/assets/ha_caldav-logo-auto.svg" width="50%">

<a href="#installation"><img alt="Home Assistant compatibility" src="https://shieldcn.dev/badge/Home_Assistant-2026.3%2B.svg?variant=outline&amp;mode=dark&amp;logo=homeassistant&amp;logoColor=18BCF2"></a>
<a href="https://github.com/ivenos/ha_caldav/releases"><img alt="Downloads" src="https://shieldcn.dev/github/downloads/ivenos/ha_caldav.svg?variant=outline&amp;mode=dark&amp;logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSJjdXJyZW50Q29sb3IiIHN0cm9rZS13aWR0aD0iMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNMjEgMTV2NGEyIDIgMCAwIDEtMiAySDVhMiAyIDAgMCAxLTItMnYtNCIvPjxwYXRoIGQ9Im03IDEwIDUgNSA1LTUiLz48cGF0aCBkPSJNMTIgMTVWMyIvPjwvc3ZnPg%3D%3D&amp;logoColor=3FB950"></a>
<a href="https://github.com/sponsors/ivenos"><img alt="Sponsor" src="https://shieldcn.dev/badge/Sponsor.svg?variant=outline&amp;mode=dark&amp;logo=githubsponsors&amp;logoColor=DB61A2"></a>

CalDAV Complete is a [Home Assistant](https://www.home-assistant.io/) integration that connects calendars and to-do lists on CalDAV servers, including editing and deleting events and changing recurring series, which the built-in [CalDAV integration](https://www.home-assistant.io/integrations/caldav/) cannot do.

</div>

---

## Features

- 🔁 Change one occurrence of a series or all later ones
- ⏰ Reminders, attendees, attachments, meeting links, categories, time zones and free/busy
- 🔔 Reminders can trigger automations
- 📝 Subtasks, start dates, priority, progress and sorting for to-dos
- ✅ Recurring to-dos move to their next date when completed
- 📨 See and answer invitations
- 📓 Journal entries, shared and delegated calendars
- 🎨 Calendar colors and names in sync with the server
- 🔎 Actions to search, import, export, move and share
- 🛡️ Writes check for changes made elsewhere
- ⚡ Unchanged calendars are not reloaded on every poll

## Installation

Requires Home Assistant 2026.3 or newer and an account on a CalDAV server.

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ivenos&repository=ha_caldav&category=integration)

Or open **Settings → Marketplace → Add from link** and add `https://github.com/ivenos/ha_caldav` as an **Integration**. Before Home Assistant 2026.11, add it to [HACS](https://hacs.xyz/) as a custom repository of type **Integration**.
<!-- ha-marketplace:exclude-end -->

Install it, restart Home Assistant and add the integration:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=ha_caldav)

Or open **Settings → Devices & services → Add integration** and search for **CalDAV Complete**.

## Configuration

Setup asks for the server URL, username and password, and whether to verify the SSL certificate. An account with two-factor authentication needs an app password. A host name is usually enough, a server without TLS needs `http://` in front, and under **Certificates** a CA bundle and a client certificate and key can be set. Once the server refuses the password, the account stops asking the server until the new password is entered.

| Option | Default | Description |
|---|---|---|
| Calendars to include | `all` | The calendars that get entities. With every calendar ticked, one added on the server gets them at the next poll too |
| Minutes between polls | `15` | How often to look for changes made outside Home Assistant, 1-1440 |
| Seconds a request may take | `30` | How long to wait for the server to answer, 5-120 |
| Days ahead | `7` | How far ahead to look for the upcoming event, 1-365 |
| Include all-day events | `on` | Whether an all-day event can be the upcoming event |
| Only busy events | `off` | Leaves out events that show as free and invitations you declined or passed on, in the state, the calendar view, automations and reminders |
| Read-only | `off` | Hides the create, edit and delete controls, and the actions refuse to write |

The last four options can also be set per calendar, only Read-only for a to-do list or journal without events. Changing the connection drops the calendars the server doesn't have from the selection and the per-calendar settings. A selection with none left includes all calendars again.

Renaming a calendar or to-do list in Home Assistant renames it on the server, and its other entities follow. A rename made while the account isn't loaded reaches the server once it is. If the account then reaches the calendar another way, such as a share instead of a delegation, the name stays in Home Assistant. A read-only calendar keeps its name there.

The calendar entity shows the upcoming event with its `url`, `status`, `transparency`, `classification`, `priority`, `categories`, `attendees`, `organizer`, `alarms` and `attachments` as attributes.

## Actions

CalDAV Complete adds actions for events, to-dos, journal entries, invitations, free/busy and calendars. [docs/actions.md](docs/actions.md) lists them and the rules for changing to-dos, series and invitations.

## Reminders

An alarm of an event in the next 35 days, or in the days ahead if that is longer, or of an open to-do fires the event `ha_caldav_reminder` with `entity_id`, `uid`, `summary`, `description`, `start` and the `alarm`, plus `recurrence_id`, `location` and `end` for an event or `due` for a to-do. Each calendar with events or to-dos also gets a reminder entity named after it, which gets the same fields except `entity_id`, with the event type `event` or `todo`, and can be picked as a trigger in the automation editor.

## Compatibility

| | [Nextcloud](https://nextcloud.com/) | [Baikal](https://sabre.io/baikal/) | [Radicale](https://radicale.org/) | [iCloud](https://www.icloud.com/calendar/) | [Synology Calendar](https://www.synology.com/en-global/dsm/feature/calendar) |
|---|:-:|:-:|:-:|:-:|:-:|
| Events, to-dos, calendar names and colors | ✅ | ✅ | ✅ | 🟡 | 🟡 |
| Journal entries | ✅ | ✅ | ✅ | ❌ | 🟡 |
| Invitations | ✅ | ✅ | ❌ | 🟡 | 🟡 |
| Busy times of a calendar | ✅ | ✅ | ✅ | ❌ | 🟡 |
| Free/busy of other people | ✅ | 🟡 | ❌ | 🟡 | 🟡 |
| Sharing a calendar | ✅ | ✅ | ❌ | ❌ | 🟡 |
| Delegated calendars | ✅ | ✅ | ❌ | ❌ | 🟡 |

✅ is tested, 🟡 is expected to work but not tested, ❌ is not available. [ADR-0001](docs/decisions/0001-supported-servers-apps-and-features.md) lists the supported servers and apps. Not supported: signing in with OAuth, and publishing a calendar under a public link.

## Roadmap to Home Assistant Core

The goal is to bring these features into the built-in CalDAV integration of Home Assistant. Each step is a small pull request that waits for a review by the Home Assistant team. Until then CalDAV Complete gets fixes and new features as usual. The [roadmap](https://ivenos.de/blog/2026/full-caldav-support) shows what is already in Home Assistant and what each step waits for.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) explains how to contribute and how the project is maintained.

## License

Copyright © Iven Schlösser. CalDAV Complete is free software, licensed under the [GNU General Public License v3.0 only](LICENSE). You may use, modify and redistribute it. Anyone distributing a modified version must release it under the same license and make its source code available.

CalDAV Complete builds on [caldav](https://github.com/python-caldav/caldav), licensed under the GNU General Public License v3.0 or later or the Apache License 2.0, [icalendar](https://github.com/PyCalendar/icalendar), licensed under the BSD 2-Clause License, [vobject](https://github.com/py-vobject/vobject), licensed under the Apache License 2.0, [recurring-ical-events](https://github.com/niccokunzmann/python-recurring-ical-events), licensed under the GNU Lesser General Public License v3.0 or later, and [python-dateutil](https://github.com/dateutil/dateutil), licensed under the Apache License 2.0 and the BSD 3-Clause License.

CalDAV Complete is not affiliated with or endorsed by the Open Home Foundation. "Home Assistant" and the "Home Assistant" logo are trademarks of the Open Home Foundation.
