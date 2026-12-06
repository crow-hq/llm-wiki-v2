---
type: Note
id: 80ff9ed50633
title: Velbrook SM-40 sensor module — datasheet Rev C
description: 'Specifications of the Velbrook Electronics SM-40 temperature and humidity
  sensor module, Rev C (February 2026): supply, accuracy, pins, ordering codes and
  revision history.'
tags:
- sm-40
- velbrook
- datasheet
- sensor
- specifications
generated:
  by: llmw2/2.0.0rc1
  at: '2026-12-06T07:10:32+00:00'
  body_hash: sha256:377c29c50d19ac984d38fbba2d4b4a77ae9c59ffeb17e639ccbc3b819d327ab1
sources:
- id: s1
  resource: /raw/20261206-071032-datasheet-sm-40-rev-c.md
  title: Datasheet SM 40 Rev C
  hash: sha256:d75a4de70d68eef59e5fa1bf684f34adc0c89867b427491f3f3613dd498f7e56
  steps:
    name: crow
    hash: dd8f1efd
changed_by:
- note: products/velbrook-sm-40-sensor-module-datasheet-rev-d.md
  type: replaces
  title: Velbrook SM-40 sensor module — datasheet Rev D
  'on': '2026-12-06'
---

# Overview
Datasheet of the Velbrook Electronics SM-40 sensor module, Revision C, February 2026. Temperature and humidity sensor with digital interface.

# Features
- Calibrated digital output
- Low-power standby mode
- Sealed housing, IP67
- Operating range -40 to 85 °C

# Specifications
Values apply at 25 °C unless otherwise noted. Section 3 lists the test conditions.

| Parameter | Min | Typ | Max | Unit |
|---|---|---|---|---|
| Supply voltage | 3.0 | 3.3 | 5.5 | V |
| Supply current, active | - | 1.2 | 1.8 | mA |
| Standby current | - | 0.4 | 1.0 | µA |
| Temperature accuracy | - | ±0.2 | ±0.4 | °C |
| Humidity accuracy | - | ±2 | ±3 | % RH |
| Response time (63%) | - | 8 | 12 | s |
| Interface clock | - | 400 | 1000 | kHz |

# Pin configuration
VDD, GND, SDA, SCL, ADDR, ALERT, NC, RST.

# Ordering
| Code | Description |
|---|---|
| SM-40-D | Digital, tape and reel |
| SM-40-E | Evaluation board |
| SM-40-F | With membrane filter |

# Revision history
- Rev. C (February 2026): standby current reduced; ALERT pin added.
- Rev. B (2024): first production release.

# See also

* [WQ-300 monitoring station — product sheet](wq-300-monitoring-station-product-sheet.md) - Specification of the WQ-300 water-quality monitoring station: parameters and ranges, cabinet and SM-40 module, maintenance (FS-12, RB-7) and list prices in EUR excl. VAT.
* [Purchase Order PO-4471 — Velbrook Electronics, SM-40 modules](purchase-order-po-4471-velbrook-electronics-sm-40-modules.md) - PO-4471 of 18 February 2026: 120 SM-40-D sensor modules and 2 SM-40-E boards from Velbrook Electronics, EUR 2,322.00 excl. VAT, delivery by 20 March 2026.
* [Operations meeting minutes — 30 July 2026](../operations/meeting-minutes/operations-meeting-minutes-30-july-2026.md) - Decisions of the 30 July 2026 operations meeting: Tamsett complaint and EUR 52 credit, OP-104 Rev. 2 on 3 August, Site D accepted, acid kits, SM-40 Rev. D, expense policy update, actions.
* [Velbrook SM-40 sensor module — datasheet Rev D](velbrook-sm-40-sensor-module-datasheet-rev-d.md) - Specifications of the Velbrook SM-40 temperature and humidity module, Rev D (September 2026): accuracy, supply, pins, ordering codes incl. SM-40-G, changes from Rev C.
