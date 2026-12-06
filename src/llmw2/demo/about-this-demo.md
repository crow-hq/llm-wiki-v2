---
type: Note
title: About this demo
description: A fictional water-monitoring company's wiki, to try browsing, the brain and questions before adding your own documents.
tags:
- demo
generated:
  by: llmw2/2.0.0rc1
  at: '2026-12-06T07:37:00+00:00'
voyage:
  kicker: What you can do with CROW
  title: Inside the brain of a company that *grows and evolves.*
  intro:
  - 'CROW is an engine you build on: it files documents into linked Markdown notes and answers from them, citing each one, with the version in force. *This demo is one brain built on it: a company''s documents.* The same engine runs agent memory, a robot''s memory, or your own app.'
  - Here it filed 46 documents of a fictional company, in 7 formats, into 49 linked notes. Some were later amended, replaced or withdrawn. The lights in its brain show what yours can do with that.
  welcome: Welcome. This is a brain built with CROW.
  hint: or scroll and pinch to explore freely · follow the lights
  exit: Exit voyage
  guide: Guide me
  meta: no model or key needed
  replay: Replay the voyage
  keys: Scroll or pinch to zoom · drag to move · double-click a cluster · click a note to read it · Esc twice to leave
  recorded: Recorded answer · CROW on this wiki
  beacons:
  - name: Every format
    eyebrow: Filing
    lens: formats
    title: Your brain takes *every format* and files it into folders it lays out itself.
    how: Drop PDF, Word, Excel, PowerPoint, OpenDocument, Markdown or text. CROW reads each file, picks its folder or makes a new one, writes a note and keeps the original under raw/. A spreadsheet gives a note per sheet.
    anchor:
    - operations/operations-review-q4-2026-presentation-by-irene-castell.md
    - operations/budget-2027-operations-draft-by-cost-centre.md
    - operations/maintenance-log-all-clients-september-2026.md
    - operations/internal-audit-report-qa-2026-03-laboratory-and-field.md
    cards:
    - note: operations/operations-review-q4-2026-presentation-by-irene-castell.md
      label: Operations review Q4 2026
      stamp: SLIDES
    - note: operations/budget-2027-operations-draft-by-cost-centre.md
      label: Budget 2027, draft
      sub: one of the 3 notes of its 3 sheets
    - note: operations/maintenance-log-all-clients-september-2026.md
      label: Maintenance log, September 2026
    - note: operations/internal-audit-report-qa-2026-03-laboratory-and-field.md
      label: Internal audit report QA-2026-03
    answer:
      q: How many requests did operations handle per quarter in 2026?
      text: 'Requests handled in 2026 (alarms, faults, visits and laboratory samples logged in the Aldervane Portal): Q1 420, Q2 580, Q3 510, and Q4 740 so far (to 30 November, so the quarter is not complete) [operations/operations-review-q4-2026-presentation-by-irene-castell.md].'
      lead: Q1 420, Q2 580, Q3 510, and Q4 740 so far (to 30 November, so the quarter is not complete)
      marks:
      - Q4 740
    measured:
      figure: 63% fewer
      text: 'LLM tokens per document: a small classifier takes the filing decisions, the LLM writes.'
      condition: 'against classic mode, where the LLM decides everything: same documents, same writer · 11 corpora · measured on library 0.8.0'
    why: 'Your documents stay as they are, in any format: every note keeps its original beside it.'
  - name: Amendments
    eyebrow: 'Update arcs: amends'
    title: You get the value *in force* after every amendment, and what it changed.
    how: Filing a document, CROW's classifier asks whether it amends, replaces or withdraws the earlier notes it names. Each yes is an update arc, written in both notes; an answer that reads the old note reads the new one too.
    anchor:
    - customers/brenmoor-dairy/service-agreement/service-agreement-sa-2026-114-brenmoor-dairy-cooperative.md
    cards:
    - note: customers/brenmoor-dairy/service-agreement/service-agreement-sa-2026-114-brenmoor-dairy-cooperative.md
      label: Service Agreement SA-2026-114
      stamp: AMENDED ×2
    - note: customers/brenmoor-dairy/fee-reviews/fee-review-notice-sa-2026-114-brenmoor-dairy-3-april-2026.md
      label: Fee Review Notice, 3 April 2026
      stamp: AMENDS IT
    - note: customers/brenmoor-dairy/service-agreement/amendment-1-to-service-agreement-sa-2026-114-brenmoor-dairy.md
      label: Amendment No. 1
      stamp: AMENDS IT
    also:
    - operations/meeting-minutes/operations-meeting-minutes-26-november-2026.md
    answer:
      q: What is the notice period for a fee change in the Brenmoor Dairy service agreement now?
      text: The notice period is ninety (90) days, with a 4% yearly cap, under Section 4.2 as replaced by Amendment No. 1 of 20 May 2026; it was sixty (60) days before [customers/brenmoor-dairy/service-agreement/amendment-1-to-service-agreement-sa-2026-114-brenmoor-dairy.md]. The 2027 fee review notice of 30 October 2026 was given 94 days ahead and meets the ninety-day period [operations/meeting-minutes/operations-meeting-minutes-26-november-2026.md].
      lead: The notice period is ninety (90) days, with a 4% yearly cap
      marks:
      - ninety (90) days
      before: it was sixty (60) days before
    why: No answer quotes a clause that is no longer in force, and every change leaves a trail you can audit.
  - name: Corrections
    eyebrow: 'Update arcs: replaces'
    title: Your brain reads the *corrected re-issue*, not the error.
    how: 'The laboratory re-issued a report with a corrected limit. CROW recorded that Rev. 1 replaces the original: the original stays readable, marked superseded, and an answer leads with the correction.'
    anchor:
    - operations/test-reports/test-report-26-0871-rev-1-brenmoor-site-a-corrected-re-issue.md
    cards:
    - note: operations/test-reports/test-report-26-0871-brenmoor-dairy-site-a-station-a1-inlet.md
      label: Test report 26-0871
      stamp: REPLACED
    - note: operations/test-reports/test-report-26-0871-rev-1-brenmoor-site-a-corrected-re-issue.md
      label: Test report 26-0871 Rev. 1
      stamp: IN FORCE
    - note: operations/test-reports/test-report-26-0902-brenmoor-dairy-site-a-repeat-sample.md
      label: Test report 26-0902, repeat sample
    also:
    - operations/internal-audit-report-qa-2026-03-laboratory-and-field.md
    answer:
      q: Which parameters of sample W-2207 (Brenmoor Site A, March 2026) were outside the reference limits?
      text: 'Only iron was outside its reference limit: 0.31 mg/L against a maximum of 0.20 mg/L [operations/test-reports/test-report-26-0871-rev-1-brenmoor-site-a-corrected-re-issue.md]. The original report 26-0871 flagged chloride (9 mg/L) as below a minimum of 12 mg/L, but that limit was wrong; the correct limit is max 250 mg/L, so chloride is within limits and the original is withdrawn [operations/test-reports/test-report-26-0871-rev-1-brenmoor-site-a-corrected-re-issue.md] [operations/internal-audit-report-qa-2026-03-laboratory-and-field.md].'
      lead: 'Only iron was outside its reference limit: 0.31 mg/L against a maximum of 0.20 mg/L'
      marks:
      - Only iron
      before: The original report 26-0871 flagged chloride (9 mg/L) as below a minimum of 12 mg/L, but that limit was wrong
    measured:
      figure: 92% vs 73%
      text: 'of questions: the right note ranked first, against the LLM deciding alone.'
      condition: 656 questions on 11 corpora, 2,019 documents · measured on library 0.8.0
    why: A wrong figure, once corrected, stops coming back in answers and reports.
  - name: Withdrawals
    eyebrow: 'Update arcs: withdraws'
    title: You know what was *withdrawn*, by which notice, and what replaced it.
    how: 'A quality notice withdraws a work instruction and a new one replaces it: both arcs are recorded. The old procedure stays readable, marked superseded; answers lead with the one in force.'
    anchor:
    - operations/procedures/quality-notice-qn-2026-07-withdrawal-of-wi-0212-sample.md
    cards:
    - note: operations/procedures/work-instruction-wi-0212-sample-preservation-for-metals.md
      label: Work Instruction WI-0212
      stamp: WITHDRAWN
    - note: operations/procedures/quality-notice-qn-2026-07-withdrawal-of-wi-0212-sample.md
      label: Quality Notice QN-2026-07
      stamp: WITHDRAWS WI-0212
    - note: operations/procedures/wi-0230-pre-acidified-sample-bottles-for-metals.md
      label: Work Instruction WI-0230
      stamp: IN FORCE
    answer:
      q: How do field technicians preserve water samples for metals today?
      text: Since 1 July 2026, under WI-0230, technicians use only sealed SB-500 bottles from the laboratory, already containing the nitric acid preservative; they check the use-by date (six months), flush the line for two minutes, fill to the line without rinsing, label the bottle, and keep it at 6 °C or below, delivering it within 48 hours [operations/procedures/wi-0230-pre-acidified-sample-bottles-for-metals.md]. They no longer carry or add acid on site; the old acid-kit procedure WI-0212 was withdrawn on 1 July 2026 [operations/procedures/quality-notice-qn-2026-07-withdrawal-of-wi-0212-sample.md].
      lead: Since 1 July 2026, under WI-0230, technicians use only sealed SB-500 bottles from the laboratory, already containing the nitric acid preservative
      marks:
      - WI-0230
      before: the old acid-kit procedure WI-0212 was withdrawn on 1 July 2026
    why: 'Teams in the field follow the procedure in force: a point every quality audit checks.'
  - name: Across areas
    eyebrow: Links and citations
    title: Your brain links documents *across departments*, and every answer cites its sources.
    how: Notes are linked to related notes wherever they are filed. An answer reads the notes and the passages of the original documents that match, and cites every note it used.
    anchor:
    - customers/brenmoor-dairy/invoicing/credit-note-cn-2026-0031-correction-of-invoice-2026-0418.md
    cards:
    - note: customers/brenmoor-dairy/invoicing/invoice-2026-0418-brenmoor-dairy-cooperative.md
      label: Invoice 2026-0418
      stamp: AMENDED
    - note: customers/brenmoor-dairy/fee-reviews/mail-section-4-2-fee-review-notice-brenmoor-sa-2026-114.md
      label: Mail, Section 4.2
    - note: operations/meeting-minutes/operations-meeting-minutes-2-april-2026.md
      label: Minutes, 2 April 2026
    - note: customers/brenmoor-dairy/invoicing/credit-note-cn-2026-0031-correction-of-invoice-2026-0418.md
      label: Credit Note CN-2026-0031
      stamp: CORRECTS IT
    answer:
      q: Why was the March 2026 invoice to Brenmoor corrected, and who acted on it?
      text: Invoice 2026-0418 (31/03/2026) billed the March maintenance fee at EUR 1,450.00, the new rate notified on 3 April 2026 that applies only from 1 July 2026; the rate in force in March was EUR 1,380.00 [customers/brenmoor-dairy/invoicing/credit-note-cn-2026-0031-correction-of-invoice-2026-0418.md]. Irene Castell (Operations) flagged it on 31 March 2026 asking Accounts to correct the invoice [customers/brenmoor-dairy/fee-reviews/mail-section-4-2-fee-review-notice-brenmoor-sa-2026-114.md]. The 2 April meeting assigned Samuel Okoro to issue the credit note by 10 April [operations/meeting-minutes/operations-meeting-minutes-2-april-2026.md]; credit note CN-2026-0031 of 07/04/2026 credited EUR 85.40, making the corrected total EUR 2,959.72 [customers/brenmoor-dairy/invoicing/credit-note-cn-2026-0031-correction-of-invoice-2026-0418.md].
      lead: Invoice 2026-0418 (31/03/2026) billed the March maintenance fee at EUR 1,450.00, the new rate notified on 3 April 2026 that applies only from 1 July 2026
      marks:
      - EUR 1,450.00
      - 1 July 2026
      more:
      - Irene Castell (Operations) flagged it on 31 March 2026
    measured:
      figure: 100% vs 60%
      text: 'on 1,000 Enron mails: the right note read at the end of the growth, against the LLM deciding alone.'
      condition: mails filed in their owners' folders · 107 questions on the first 200 mails, before 1.0
    why: One question gets the whole story from sales, accounts and operations, with the documents to check it.
  - name: Stale docs
    eyebrow: Stale documents
    title: You catch documents that have *gone stale* before they mislead someone.
    how: Nobody rewrote the onboarding checklist, but the procedures it teaches were withdrawn or replaced. Asked about it, the answer follows their update arcs and says what is out of date.
    anchor:
    - human-resources/onboarding-checklist-field-technicians.md
    cards:
    - note: human-resources/onboarding-checklist-field-technicians.md
      label: Onboarding checklist
      stamp: ASKED ABOUT
    - note: operations/procedures/work-instruction-wi-0212-sample-preservation-for-metals.md
      label: WI-0212
      stamp: WITHDRAWN
    - note: operations/procedures/procedure-op-104-alarm-response.md
      label: Procedure OP-104
      stamp: REPLACED
    also:
    - operations/procedures/wi-0230-pre-acidified-sample-bottles-for-metals.md
    - operations/procedures/procedure-op-104-alarm-response-revision-2.md
    answer:
      q: Is the onboarding checklist for field technicians up to date?
      text: No. The checklist (version of 16 February 2026) is out of date on two points [human-resources/onboarding-checklist-field-technicians.md]. It still has training on Work Instruction WI-0212 including the nitric acid kit, but WI-0212 was withdrawn on 1 July 2026 and replaced by WI-0230 (pre-acidified bottles, no acid kits) [operations/procedures/quality-notice-qn-2026-07-withdrawal-of-wi-0212-sample.md] [operations/procedures/wi-0230-pre-acidified-sample-bottles-for-metals.md]. It also has training on OP-104 without a revision, while Rev. 2 of 3 August 2026 replaced the version in force [operations/procedures/procedure-op-104-alarm-response-revision-2.md]. The notes show no later version of the checklist; the audit also notes the WI-0230 training status of technicians [operations/internal-audit-report-qa-2026-03-laboratory-and-field.md].
      lead: No. The checklist (version of 16 February 2026) is out of date on two points
      marks:
      - No.
      more:
      - WI-0212 was withdrawn on 1 July 2026 and replaced by WI-0230
    why: Onboarding material, policies and checklists get reviewed when what they rest on changes, not after a mistake.
  why:
    name: Build your own
    eyebrow: Build your own · why CROW 2.0
    caption: The same engine runs agent memory, a robot's memory, or your own app
    title: CROW is the brain engine for enterprises, professionals and individual users. *It starts from this base and can be calibrated to your needs.*
    build:
      title: Build your own
      intro: 'This company wiki is one brain built on the engine. Three more ways to start:'
      items:
      - name: Company and professional brain
        text: The documents of a team, a firm or a practice become a wiki that cites them in every answer and stays current when they are revised.
        figure: 99.5%
        figure_text: the right note is among those it reads
        start: uvx llmwiki2 demo
      - name: Agentic memory
        text: Claude Code, Codex or a hundred agents of your own share *one memory* over MCP; what it confirmed survives a killed process.
        figure: 8 ms
        figure_text: to confirm a memory; 0 lost with 100 agents (test models)
        start: uv tool install "llmwiki2[mcp]" then llmwiki2 setup
      - name: Robotic brain
        preview: true
        text: 'A robot''s memory that outlives its process: kill it, and a new one opens the same folder and carries on. Shown in simulation.'
        figure: 3 of 3
        figure_text: confirmed memories found after the kill
        start: llmwiki2 mcp
      - name: Build on it
        text: 'A Python library: the web page, the command line and the MCP server are starting points for your own app.'
        start: pip install llmwiki2, then import llmw2
    figures:
      title: Measured
      items:
      - key: Accuracy
        figure: 99.5%
        text: 'of questions: the right note is among those read (79% with the LLM deciding alone)'
        condition: 656 questions · 11 corpora · 2,019 documents · measured on library 0.8.0
      - key: As it grows
        figure: 100% vs 60%
        text: 'on 1,000 Enron mails: the right note read at the end, against the LLM deciding alone'
        condition: 107 questions on the first 200 mails, before 1.0
      - key: LLM tokens
        figure: 63% fewer
        text: 'LLM tokens per document: a small classifier takes the filing decisions, the LLM writes.'
        condition: against classic mode · 11 corpora, 2,019 documents · measured on library 0.8.0
      - key: Speed
        figure: 8 ms
        text: to confirm a memory (about 16 s in 1.0.5)
        condition: it returns once the memory is in a journal on disk · on 2.0.0rc1, 8 MCP sessions
      - key: Resilience
        figure: 0 lost
        text: of 502 confirmed memories, with 100 agents and 24 of them killed mid-write
        condition: process kills, not a power cut · test models, WSL2
      - key: Crash-safe
        figure: 0 lost
        text: confirmed memories in 200 process kills
        condition: a new journal on disk; files nothing twice · test models
      - key: Formats
        figure: 7 kinds
        text: 'in this demo: PDF, Word, Excel, PowerPoint, OpenDocument, Markdown and text; a spreadsheet gives a note per sheet'
        condition: 46 documents, 49 notes
    calibrate:
      title: Calibrate
      intro: 'The baseline is a starting point: tune it to your needs.'
      items:
      - models, cloud or local
      - classifier
      - confidence thresholds
      - folders and areas
      - levers, off by default
    source: 'Figures: our own measurements, conditions as stated; the token and retrieval figures were measured on library 0.8.0, not yet re-run on 2.0.'
    next: Ask your own questions
  connect:
    name: Your turn
    eyebrow: Your turn
    button: Ask your own questions
    title: Ask your own questions. *Choose where the model runs.*
    intro: 'Everything so far ran with no model: the answers were recorded by CROW on this wiki. To ask your own, connect one. Read this first, then choose.'
    cloud:
      label: Cloud
      title: Paste an API key
      provider: openrouter
      pros:
      - 'Fastest: answers in seconds'
      - Nothing to download
      warn:
      - The text of the notes an answer reads goes to the provider you pick
      action: Connect a provider
    local:
      label: Local
      title: Models on this computer
      provider: ollama
      pros:
      - Nothing leaves the machine
      - No key, no account
      warn:
      - A download first (gigabytes); an answer can take a minute or more, depending on the hardware
      action: Set up local models
    without: You can still browse every note, explore the brain, and search the wiki (instant, no model).
    later: 'Not now: keep exploring'
  explore:
    eyebrow: Free exploration
    title: The same engine, on *your* documents.
    items:
    - mark: MD
      title: Plain Markdown, no lock-in.
      text: 'Every note is a file in a folder: open it in any editor, diff it, keep it in git.'
    - mark: ⇄
      title: Cloud or local, your choice.
      text: Any OpenAI-compatible provider, or models on your own machines (a download; speed depends on the hardware).
    - mark: MCP
      title: Memory for agents.
      text: Claude Code, Codex or any MCP client recall from the wiki and file what they learn in it.
    - mark: 1k
      title: Holds up as it grows.
      text: On 1,000 Enron mails CROW read the right note for every question at each step of the growth.
  recorded_answers:
  - q: What did we quote Kelstow Paper Mill, for how many stations?
    text: 'The current quotation, Q-2026-212 Rev. 1 of 30 October 2026, is for five WQ-300 stations: EUR 78,300.00 one-off after a 5% discount, plus EUR 2,300.00 per month maintenance over 24 months, valid until 29 December 2026 [customers/quote-q-2026-212-rev-1-kelstow-paper-mill-five-wq-300.md]. It replaces the original quote of 5 October 2026 for four stations (EUR 65,600.00 one-off, EUR 1,900.00 per month), which is no longer valid [customers/quote-q-2026-212-rev-1-kelstow-paper-mill-five-wq-300.md]. Kelstow accepted Rev. 1 on 18 November 2026 with order KPM-88213 [operations/meeting-minutes/operations-meeting-minutes-26-november-2026.md].'
    lead: The current quotation, Q-2026-212 Rev. 1 of 30 October 2026, is for five WQ-300 stations
    marks:
    - five WQ-300 stations
    before: It replaces the original quote of 5 October 2026 for four stations
sources:
- id: s1
  resource: /raw/20261206-073700-about-this-demo.md
  title: About this demo
---

This wiki belongs to **Aldervane Water Systems**, a company that does not exist. It sells, installs and maintains
water-quality monitoring stations for a dairy, a brewery and a paper mill, and runs its own laboratory. CROW filed it
from documents of the kinds a company keeps: contracts and an amendment, datasheets, laboratory reports and a corrected
re-issue, invoices and a credit note, a budget spreadsheet, slides, mail, minutes, procedures and policies, in PDF, Word,
Excel, PowerPoint, OpenDocument, Markdown and plain text.

- every note sits in a folder the librarian chose, and keeps the document it came from under `raw/`;
- related notes are joined by *See also* links, drawn as ember filaments in the **Brain** view;
- when a later document amends, replaces or withdraws an earlier one, both notes record it, and answers read which one is
  in force (the 11 arcs of this wiki carry the day it was filed, not the date of the document).

Explore its brain from the home page, browse the folders, open the Brain, or ask (asking needs a model: set one in Settings), for example
*"What is the notice period for a fee change at Brenmoor now?"*, *"What is the typical response time of the SM-40 sensor
module?"*, *"How much does Brenmoor owe on invoice 2026-0418?"* or *"Is the onboarding checklist for field technicians up
to date?"*.
Drop your own files and they are filed next to these notes; this copy of the demo is yours to change.
