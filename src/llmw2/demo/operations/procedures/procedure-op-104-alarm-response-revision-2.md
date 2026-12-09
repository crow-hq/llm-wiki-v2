---
type: Note
id: 9138c2e85b55
title: Procedure OP-104 — Alarm response, Revision 2
description: 'OP-104 Rev. 2 of 3 August 2026, replacing Rev. 1: 20-minute acknowledgement,
  backup paging, escalation at 40 minutes, arrival one hour before client response
  time, firmware 3.4.'
tags:
- op-104
- alarm-response
- procedure
- wq-300
- escalation
generated:
  by: llmw2/2.0.0rc1
  at: '2026-12-06T07:28:30+00:00'
  body_hash: sha256:9188ca4d7c64624dcec3c572e2ec412a7286536fcb0ef2e1c93dbe35c0520089
sources:
- id: s1
  resource: /raw/20261206-072830-procedure-op-104-alarm-response-rev-2.md
  title: Procedure OP 104 Alarm Response Rev 2
  hash: sha256:b244010f25d675e8f6e1ac213de747b89ad9253fcdd5a7158ef2ecf37a0ad91a
  steps:
    name: crow
    hash: dd8f1efd
changes:
- note: operations/procedures/procedure-op-104-alarm-response.md
  type: replaces
  title: Procedure OP-104 — Alarm response
  'on': '2026-12-06'
---

# Overview
Procedure OP-104: Alarm response, Revision 2, 3 August 2026. Owner: Irene Castell, Head of Operations. This revision replaces OP-104 Alarm Response Revision 1 of 15 January 2026, which is no longer in force.

# Why it changed
After the late response at Tamsett Brewing on 19 June 2026 (complaint CC-2026-04), pages that nobody acknowledges now escalate.

# Scope
Critical alarms from WQ-300 stations at client sites, at any time of day.

# Steps
1. The station sends the critical alarm to the Aldervane Portal, which pages the on-call technician on the rota.
2. The on-call technician acknowledges the page within 20 minutes.
3. If the page is not acknowledged within 20 minutes, the Portal pages the backup technician. After 40 minutes it calls the Field Service Lead, who makes sure someone is on the way.
4. The technician must arrive on site at least one hour before the response time of the client's service agreement runs out (for example within three hours for Brenmoor Dairy, five hours for Tamsett Brewing).
5. On site: make the station safe, find the cause, fix it or arrange the repair, and inform the client contact.
6. The Field Service Lead checks the rota phone numbers every Monday.

# Requirements
Stations must run firmware 3.4 or later for backup paging.

# Records
Record the alarm, acknowledgement time, arrival time and action in the maintenance log within 24 hours.

# See also

* [Procedure OP-104 — Alarm response](procedure-op-104-alarm-response.md) - How Aldervane responds to critical alarms from WQ-300 stations: paging the on-call technician, 30-minute acknowledgement, arrival within the client's response time, review and records (OP-104 Rev 1).
* [Complaint CC-2026-04 — Tamsett Brewing, late alarm response 19 June 2026](../../customers/tamsett-brewing/complaint-cc-2026-04-tamsett-brewing-late-alarm-response-19.md) - Complaint about TB-2 critical alarm answered after 6 h 55 min instead of six hours: cause (old rota phone number), EUR 52.00 service credit, OP-104 revision; closed 3 August 2026.
* [WQ-300 firmware 3.4 — release notes](../../products/wq-300-firmware-3-4-release-notes.md) - What WQ-300 firmware 3.4 (8 September 2026) adds and fixes: SM-40 Rev. D support, backup paging for OP-104 Rev. 2, cleaning-cycle hold, and how to update.
