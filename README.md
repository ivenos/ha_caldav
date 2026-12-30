<div align="center">

<img alt="CalDAV Complete" src="https://raw.githubusercontent.com/ivenos/ha_caldav/main/.github/assets/ha_caldav-logo-auto.svg" width="50%">

<a href="#installation"><img alt="Home Assistant compatibility" src="https://shieldcn.dev/badge/Home_Assistant-2026.3%2B.svg?variant=outline&amp;size=sm&amp;mode=dark&amp;logo=homeassistant&amp;logoColor=18BCF2"></a>
<a href="https://github.com/ivenos/ha_caldav/releases"><img alt="Downloads" src="https://shieldcn.dev/github/downloads/ivenos/ha_caldav.svg?variant=outline&amp;size=sm&amp;mode=dark&amp;logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSJjdXJyZW50Q29sb3IiIHN0cm9rZS13aWR0aD0iMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNMjEgMTV2NGEyIDIgMCAwIDEtMiAySDVhMiAyIDAgMCAxLTItMnYtNCIvPjxwYXRoIGQ9Im03IDEwIDUgNSA1LTUiLz48cGF0aCBkPSJNMTIgMTVWMyIvPjwvc3ZnPg%3D%3D&amp;logoColor=3FB950"></a>
<a href="https://github.com/sponsors/ivenos"><img alt="Sponsor" src="https://shieldcn.dev/badge/Sponsor.svg?variant=outline&amp;size=sm&amp;mode=dark&amp;logo=githubsponsors&amp;logoColor=DB61A2"></a>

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

Setup asks for the server URL, username and password. The host name of the server is usually enough. An account with two-factor authentication needs an app password.

## Usage

- Calendars and to-do lists appear under **Calendar** and **To-do lists** in Home Assistant.
- Each calendar also has a reminder entity. Pick it as the trigger of an automation that runs when a reminder is due.
- [Actions](docs/actions.md) let automations and scripts search, change, import, export, move and share.

## Configuration

These options are in the settings of the integration:

| Option | Default | Description |
|---|---|---|
| Calendars to include | `all` | The calendars that get entities. `all` includes calendars added later |
| Minutes between polls | `15` | How often to look for changes made outside Home Assistant, 1-1440 |
| Seconds a request may take | `30` | How long to wait for the server to answer, 5-120 |
| Days ahead | `7` | How far ahead to look for the upcoming event, 1-365 |
| Include all-day events | `on` | Whether an all-day event can be the upcoming event |
| Only busy events | `off` | Leaves out events that show as free and invitations you declined or passed on |
| Read-only | `off` | Hides the create, edit and delete controls, and the actions refuse to write |

## Compatibility

| | [Nextcloud](https://nextcloud.com/) | [Baikal](https://sabre.io/baikal/) | [Radicale](https://radicale.org/) | [SOGo](https://www.sogo.nu/) | [iCloud](https://www.icloud.com/calendar/) | [Synology Calendar](https://www.synology.com/en-global/dsm/feature/calendar) |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| Events, calendar names and colors | ✅ | ✅ | ✅ | ✅ | 🟡 | 🟡 |
| To-dos | ✅ | ✅ | ✅ | ✅ | ❌ | 🟡 |
| Journal entries | ✅ | ✅ | ✅ | ❌ | ❌ | 🟡 |
| Invitations | ✅ | ✅ | ❌ | ✅ | 🟡 | 🟡 |
| Busy times of a calendar | ✅ | ✅ | ✅ | ❌ | ❌ | 🟡 |
| Free/busy of other people | ✅ | ✅ | ❌ | ❌ | 🟡 | 🟡 |
| Sharing a calendar | ✅ | ✅ | ❌ | ❌ | ❌ | 🟡 |
| Delegated calendars | ✅ | ✅ | ❌ | ✅ | ❌ | 🟡 |

✅ is tested, 🟡 is expected to work but not tested, ❌ is not available. Signing in with OAuth and publishing a calendar under a public link are not supported.

## Roadmap to Home Assistant Core

The goal is to bring these features into the built-in CalDAV integration of Home Assistant. Each step is a small pull request that waits for a review by the Home Assistant team. Until then CalDAV Complete gets fixes and new features as usual. The [roadmap](https://ivenos.de/blog/2026/full-caldav-support) shows what is already in Home Assistant and what each step waits for.

## Documentation

- [Configuration](docs/configuration.md): certificates, options per calendar, and renaming calendars
- [Automations](docs/automations.md): the data of reminders and the attributes of calendars
- [Actions](docs/actions.md): every action, and the rules for to-dos, series and invitations
- [Supported servers and apps](docs/architecture/supported-servers-apps-and-features.md): what is supported and why
- [Architecture](docs/architecture/README.md): how CalDAV Complete works, its goals and its decisions
- [Contributing](CONTRIBUTING.md): how to contribute and how the project is maintained

## License

Copyright © Iven Schlösser. CalDAV Complete is free software, licensed under the [GNU General Public License v3.0 only](LICENSE). You may use, modify and redistribute it. Anyone distributing a modified version must release it under the same license and make its source code available.

The CalDAV Complete logo is not covered by this license. You may pass it on with unmodified copies of CalDAV Complete. If you release a modified version, give it its own logo.

CalDAV Complete builds on [caldav](https://github.com/python-caldav/caldav), licensed under the GNU General Public License v3.0 or later or the Apache License 2.0, [icalendar](https://github.com/PyCalendar/icalendar), licensed under the BSD 2-Clause License, [vobject](https://github.com/py-vobject/vobject), licensed under the Apache License 2.0, [recurring-ical-events](https://github.com/PyCalendar/recurring-ical-events), licensed under the GNU Lesser General Public License v3.0 or later, and [python-dateutil](https://github.com/dateutil/dateutil), licensed under the Apache License 2.0 and the BSD 3-Clause License.

CalDAV Complete is not affiliated with or endorsed by the Open Home Foundation. "Home Assistant" and the "Home Assistant" logo are trademarks of the Open Home Foundation.
