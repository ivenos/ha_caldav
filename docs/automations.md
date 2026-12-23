# Automations

## Reminders

A reminder fires for an alarm of an event or an open to-do. Events are covered for the next 35 days, or for the days ahead if that is longer.

There are two ways to use it as a trigger:

- The reminder entity of the calendar, with the trigger **Event received** in newer versions of Home Assistant. Its event type is `event` or `todo`. A state trigger works too, but also runs when the account is reloaded.
- The event `ha_caldav_reminder`, which covers all calendars and also carries the `entity_id`.

| Field | Events | To-dos |
|---|:-:|:-:|
| `uid`, `summary`, `description`, `start`, `alarm` | ✅ | ✅ |
| `end`, `location`, `recurrence_id` | ✅ | - |
| `due` | - | ✅ |

## Calendar attributes

The calendar entity shows the upcoming event. Besides the attributes of every calendar in Home Assistant it has `url`, `status`, `transparency`, `classification`, `priority`, `categories`, `attendees`, `organizer`, `alarms` and `attachments`.
