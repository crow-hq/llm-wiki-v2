---
type: Source
title: Procedure OP 104 Alarm Response Rev 2
resource: Procedure OP-104 Alarm Response Rev 2.md
hash: sha256:b244010f25d675e8f6e1ac213de747b89ad9253fcdd5a7158ef2ecf37a0ad91a
generated:
  by: llmw2/2.0.0rc1
  at: '2026-12-06T07:28:30+00:00'
---

# Procedure OP-104: Alarm response, Revision 2

Revision 2, 3 August 2026. Owner: Irene Castell, Head of Operations. This revision replaces OP-104 Alarm Response Revision 1 of 15 January 2026, which is no longer in force.

## Why it changed

After the late response at Tamsett Brewing on 19 June 2026 (complaint CC-2026-04), pages that nobody acknowledges now escalate.

## Scope

Critical alarms from WQ-300 stations at client sites, at any time of day.

## Steps

1. The station sends the critical alarm to the Aldervane Portal, which pages the on-call technician on the rota.
2. The on-call technician acknowledges the page within 20 minutes.
3. If the page is not acknowledged within 20 minutes, the Portal pages the backup technician. After 40 minutes it calls the Field Service Lead, who makes sure someone is on the way.
4. The technician must arrive on site at least one hour before the response time of the client's service agreement runs out (for example within three hours for Brenmoor Dairy, five hours for Tamsett Brewing).
5. On site: make the station safe, find the cause, fix it or arrange the repair, and inform the client contact.
6. The Field Service Lead checks the rota phone numbers every Monday.

## Requirements

Stations must run firmware 3.4 or later for backup paging.

## Records

Record the alarm, acknowledgement time, arrival time and action in the maintenance log within 24 hours.
