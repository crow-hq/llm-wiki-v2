---
type: Note
id: 4064a8b88665
title: Velbrook SM-40 sensor module — datasheet Rev D
description: 'Specifications of the Velbrook SM-40 temperature and humidity module,
  Rev D (September 2026): accuracy, supply, pins, ordering codes incl. SM-40-G, changes
  from Rev C.'
tags:
- sm-40
- velbrook
- datasheet
- sensor
- rev-d
generated:
  by: llmw2/2.0.0rc1
  at: '2026-12-06T07:29:38+00:00'
  body_hash: sha256:28936959f2d0e92ba68e658838f93f10edba89673f809ae00bd7694c4d37ed29
sources:
- id: s1
  resource: /raw/20261206-072938-datasheet-sm-40-rev-d.md
  title: Datasheet SM 40 Rev D
  hash: sha256:628788fc475a2590e84e20e8cdf5918288c30b8a0b01d9c1c962ac9d05bbe15c
  steps:
    name: crow
    hash: dd8f1efd
changes:
- note: products/velbrook-sm-40-sensor-module-datasheet-rev-c.md
  type: replaces
  title: Velbrook SM-40 sensor module — datasheet Rev C
  'on': '2026-12-06'
---

# Overview
Velbrook Electronics datasheet for the SM-40 sensor module (temperature and humidity sensor, digital interface), Revision D, September 2026. This revision supersedes the SM-40 datasheet Rev. C of February 2026, which is no longer valid.

# Features
- Calibrated digital output
- Low-power standby mode
- Sealed housing, IP67
- Operating range -40 to 85 °C
- New: optional conformal coating for humid cabinets (SM-40-G)

# Specifications
Values apply at 25 °C unless otherwise noted.

| Parameter | Min | Typ | Max | Unit |
|---|---|---|---|---|
| Supply voltage | 3.0 | 3.3 | 5.5 | V |
| Supply current, active | - | 1.1 | 1.6 | mA |
| Standby current | - | 0.3 | 0.8 | µA |
| Temperature accuracy | - | ±0.15 | ±0.3 | °C |
| Humidity accuracy | - | ±2 | ±3 | % RH |
| Response time (63%) | - | 6 | 9 | s |
| Interface clock | - | 400 | 1000 | kHz |

# Pin configuration
VDD, GND, SDA, SCL, ADDR, ALERT, NC, RST. Pin-compatible with Rev. C.

# Ordering
| Code | Description |
|---|---|
| SM-40-D | Digital, tape and reel |
| SM-40-E | Evaluation board |
| SM-40-F | With membrane filter |
| SM-40-G | With conformal coating (new) |

# Changes from Rev. C
Response time improved from 8 s to 6 s typical; temperature accuracy improved from ±0.2 to ±0.15 °C typical; active and standby current reduced; SM-40-G added. Host firmware must read the new calibration register at start-up.

# See also

* [Velbrook SM-40 sensor module — datasheet Rev C](velbrook-sm-40-sensor-module-datasheet-rev-c.md) - Specifications of the Velbrook Electronics SM-40 temperature and humidity sensor module, Rev C (February 2026): supply, accuracy, pins, ordering codes and revision history.
* [Purchase Order PO-4471 — Velbrook Electronics, SM-40 modules](purchase-order-po-4471-velbrook-electronics-sm-40-modules.md) - PO-4471 of 18 February 2026: 120 SM-40-D sensor modules and 2 SM-40-E boards from Velbrook Electronics, EUR 2,322.00 excl. VAT, delivery by 20 March 2026.
* [WQ-300 firmware 3.4 — release notes](wq-300-firmware-3-4-release-notes.md) - What WQ-300 firmware 3.4 (8 September 2026) adds and fixes: SM-40 Rev. D support, backup paging for OP-104 Rev. 2, cleaning-cycle hold, and how to update.
