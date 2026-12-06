---
type: Note
id: f49e683e8c7c
title: WQ-300 firmware 3.4 — release notes
description: 'What WQ-300 firmware 3.4 (8 September 2026) adds and fixes: SM-40 Rev.
  D support, backup paging for OP-104 Rev. 2, cleaning-cycle hold, and how to update.'
tags:
- wq-300
- firmware
- release-notes
- sm-40
- op-104
generated:
  by: llmw2/2.0.0rc1
  at: '2026-12-06T07:29:55+00:00'
  body_hash: sha256:0e065aeb5f0d74af58e8b47c1ab99524fe7b0f295af4da4683bf3aa816e4b9f0
sources:
- id: s1
  resource: /raw/20261206-072955-release-notes-wq-300-firmware-3-4.md
  title: Release Notes WQ 300 Firmware 3.4
  hash: sha256:4fd24b8ec13918df7dd3a8a154864f5d324034dd60afac8df6d3b9ada219e738
  steps:
    name: crow
    hash: dd8f1efd
---

# Overview
Release notes of WQ-300 firmware 3.4, released 8 September 2026 by Aldervane Engineering. Applies to all WQ-300 stations with controller board CB-3.

# New
- Support for SM-40 Rev. D: the station reads the new calibration register of the SM-40 sensor module Rev. D at start-up. Stations fitted with Rev. D modules must run firmware 3.4 or later; Rev. C modules keep working.
- Second paging contact: an unacknowledged critical alarm now pages a backup contact after a set delay (default 20 minutes), as required by procedure OP-104 Rev. 2.
- Cleaning-cycle hold: turbidity readings are held during the automatic cleaning cycle, so the cycle no longer raises false turbidity alarms.

# Fixed
- The iron reading could stay frozen after a reagent pack change until the station was restarted.
- Daily report e-mails showed times in UTC instead of local time.

# How to update
Field technicians update stations during the monthly visit with the service laptop. Record the update in the maintenance log as "firmware 3.4".

# See also

* [Velbrook SM-40 sensor module — datasheet Rev D](velbrook-sm-40-sensor-module-datasheet-rev-d.md) - Specifications of the Velbrook SM-40 temperature and humidity module, Rev D (September 2026): accuracy, supply, pins, ordering codes incl. SM-40-G, changes from Rev C.
* [Procedure OP-104 — Alarm response, Revision 2](../operations/procedures/procedure-op-104-alarm-response-revision-2.md) - OP-104 Rev. 2 of 3 August 2026, replacing Rev. 1: 20-minute acknowledgement, backup paging, escalation at 40 minutes, arrival one hour before client response time, firmware 3.4.
* [WQ-300 monitoring station — product sheet](wq-300-monitoring-station-product-sheet.md) - Specification of the WQ-300 water-quality monitoring station: parameters and ranges, cabinet and SM-40 module, maintenance (FS-12, RB-7) and list prices in EUR excl. VAT.
