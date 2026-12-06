---
type: Source
title: Release Notes WQ 300 Firmware 3.4
resource: Release Notes WQ-300 Firmware 3.4.md
hash: sha256:4fd24b8ec13918df7dd3a8a154864f5d324034dd60afac8df6d3b9ada219e738
generated:
  by: llmw2/2.0.0rc1
  at: '2026-12-06T07:29:55+00:00'
---

# WQ-300 firmware 3.4: release notes

Released 8 September 2026 by Aldervane Engineering. Applies to all WQ-300 stations with controller board CB-3.

## New

- **Support for SM-40 Rev. D.** The station reads the new calibration register of the SM-40 sensor module Rev. D at start-up. Stations fitted with Rev. D modules must run firmware 3.4 or later; Rev. C modules keep working.
- **Second paging contact.** An unacknowledged critical alarm now pages a backup contact after a set delay (default 20 minutes), as required by procedure OP-104 Rev. 2.
- **Cleaning-cycle hold.** Turbidity readings are held during the automatic cleaning cycle, so the cycle no longer raises false turbidity alarms.

## Fixed

- The iron reading could stay frozen after a reagent pack change until the station was restarted.
- Daily report e-mails showed times in UTC instead of local time.

## How to update

Field technicians update stations during the monthly visit with the service laptop. Record the update in the maintenance log as "firmware 3.4".
