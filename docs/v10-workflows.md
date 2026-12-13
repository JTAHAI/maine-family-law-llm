---
layout: default
title: v10 Empowerment Edition workflow preview
description: Follow a fictional Maine family-law matter from the first question to source, evidence, draft, and filing review. Preview screenshots, not a Store availability announcement.
permalink: /v10-workflows/
---

<style>
.v10-tour { --v10-line: #cbdcda; --v10-ink: #15323d; --v10-copy: #365560; --v10-teal: #086259; }
.v10-tour .v10-hero { padding: clamp(2.5rem, 7vw, 6rem) 0 2.25rem; background: #eaf5f2; border-bottom: 1px solid var(--v10-line); }
.v10-tour h1 { max-width: 18ch; font-size: clamp(2.5rem, 7vw, 5.1rem); line-height: 1.02; margin: .2em 0 .3em; }
.v10-tour h2 { line-height: 1.14; }
.v10-tour .v10-lead { max-width: 63ch; color: var(--v10-copy); font-size: clamp(1.08rem, 2vw, 1.4rem); }
.v10-tour .v10-note { max-width: 76ch; padding: .8rem 1rem; border-left: 4px solid var(--v10-teal); background: #fbfdfc; color: var(--v10-ink); }
.v10-tour .v10-jumps { display: flex; flex-wrap: wrap; gap: .75rem 1.3rem; margin: 1.35rem 0; }
.v10-tour .v10-jumps a { color: var(--v10-teal); text-underline-offset: .2em; font-weight: 650; }
.v10-tour .v10-block { padding: 2.35rem 0; border-bottom: 1px solid var(--v10-line); scroll-margin-top: 1rem; }
.v10-tour .v10-block > :is(p,ol,ul) { max-width: 79ch; }
.v10-tour .v10-block li { margin: .45rem 0; }
.v10-tour .v10-eyebrow { color: var(--v10-teal); font-size: .81rem; letter-spacing: .14em; text-transform: uppercase; font-weight: 750; }
.v10-tour .v10-shot { margin: 1.2rem 0 0; padding: .6rem; border: 1px solid var(--v10-line); border-radius: 1rem; background: #fff; box-shadow: 0 8px 26px #18394212; }
.v10-tour .v10-shot a { display: block; border-radius: .65rem; overflow: hidden; }
.v10-tour .v10-shot img { width: 100%; height: auto; display: block; }
.v10-tour .v10-shot figcaption { padding: .7rem .45rem .2rem; color: var(--v10-copy); font-size: .95rem; }
.v10-tour .v10-grid { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); column-gap: 1.25rem; }
.v10-tour a:focus-visible { outline: 3px solid #08776a; outline-offset: 4px; }
@media (max-width: 760px) { .v10-tour .v10-grid { grid-template-columns: 1fr; } }
</style>

<div class="v10-tour">
<section class="v10-hero">
  <div class="shell">
    <p class="v10-eyebrow">Windows desktop · v10.0.0 candidate preview</p>
    <h1>Your family. Your rights. Your voice.</h1>
    <p class="v10-lead">Follow a fictional Maine family-law matter through the Empowerment Edition. See how to ask a question, find the supporting passage, and prepare a working draft without mistaking it for an approved filing.</p>
    <p class="v10-note"><strong>Preview, not a release announcement.</strong> These screenshots come from the v10 frozen workbench using fictional data. The matter records and authority counts shown are test fixtures. The screenshots do not show an installed or Store-qualified package. Windows certification and installed clean-install, upgrade, and offline checks are pending. <a href="{{ '/release-status/' | relative_url }}">Check release status</a>.</p>
    <nav class="v10-jumps" aria-label="Workflow guide sections">
      <a href="#start">Start in chat</a><a href="#matter">Choose a matter</a><a href="#sources">Inspect evidence</a>
      <a href="#timeline">Review changes</a><a href="#draft">Prepare a draft</a><a href="#boundaries">Local-only boundaries</a>
    </nav>
  </div>
</section>

<div class="shell">
<section id="start" class="v10-block">
  <p class="v10-eyebrow">01 · Start in chat</p>
  <h2>Ask in your own words, or start from an example</h2>
  <ol>
    <li>Choose <strong>Understand my rights</strong>, <strong>Organize records</strong>, <strong>Prepare for court</strong>, <strong>Start a draft</strong>, or <strong>Safety support</strong>. A starter gives you an editable question; it does not send it.</li>
    <li>Choose <strong>Maine law</strong>, <strong>My records</strong>, or <strong>Both</strong> before sending. Both is the initial selection. If you have not selected a matter, do not assume that private records are included.</li>
    <li>The <strong>Child Impact Lens</strong> starts on for a new setup. It helps frame a question around the child’s needs and practical circumstances. It is not a finding about a child, a legal test, or a prediction.</li>
    <li>Open the <strong>STAND UP guide</strong> when you need a checklist for securing records, following court steps, reviewing evidence, or locating safety resources. Its links open tools; they do not file anything.</li>
  </ol>
  <figure class="v10-shot"><a href="{{ '/assets/v10-preview/workbench.png' | relative_url }}"><img src="{{ '/assets/v10-preview/workbench.png' | relative_url }}" width="1440" height="810" fetchpriority="high" alt="The v10 chat showing editable starting points, Both selected, and Child Impact Lens enabled"></a><figcaption>Start with an editable question. The selected source lane, Child Impact Lens, and local status are visible before you send.</figcaption></figure>
</section>

<section id="matter" class="v10-block">
  <p class="v10-eyebrow">02 · Choose the record</p>
  <h2>Keep each matter separate</h2>
  <ol>
    <li>Use the matter selector at the top of the workbench to choose or create a private matter. Confirm the active matter name before adding records, changing a timeline, or opening a draft.</li>
    <li>Switch to the full <strong>Workbench</strong> for evidence tools. Choose the files you want to import. The record view helps you check filenames, source references, and whether a file needs attention before you rely on it.</li>
    <li>Open a record from its inventory entry or source card. Inspect the selected passage and page reference, then return to its original document when an excerpt is not enough. Keep originals separate from working copies or redactions.</li>
  </ol>
  <p>Practice with fictional documents before opening private family records. This page contains no real matter records.</p>
</section>

<section id="sources" class="v10-block">
  <p class="v10-eyebrow">03 · Inspect the support</p>
  <h2>Distinguish official authority, the record, and generated analysis</h2>
  <ol>
    <li><strong>Official sources:</strong> check the jurisdiction, date, and passage behind a citation. Current-law research depends on a current official source collection that the app has accepted. A model answer cannot replace missing or stale authority.</li>
    <li><strong>Private record:</strong> open the exact local passage behind a claim. Confirm who said what, the date, and whether nearby material changes its meaning. A record can document an allegation without proving it true.</li>
    <li><strong>Generated analysis:</strong> use it for questions, organizing the record, or a working draft. Mark points that need a source, a response, or independent human review instead of filling the gap with a guess.</li>
  </ol>
  <figure class="v10-shot"><a href="{{ '/assets/v10-preview/record-source.png' | relative_url }}"><img src="{{ '/assets/v10-preview/record-source.png' | relative_url }}" width="1920" height="1080" loading="lazy" alt="The record inspector for a fictional matter showing the selected record and its source details"></a><figcaption>Open a fictional record from its evidence link and inspect the exact source without leaving the workbench.</figcaption></figure>
</section>

<section id="timeline" class="v10-block">
  <p class="v10-eyebrow">04 · Review the sequence</p>
  <h2>Make a timeline you can explain and revisit</h2>
  <ol>
    <li>Build a timeline from the active matter’s records. Select an event to see its linked source. Do not change an original document to make it match a timeline entry.</li>
    <li>When an event needs correction, record the proposed date or description and a reason. Review the proposal before accepting it so the change and its source remain inspectable.</li>
    <li>Record missing or conflicting evidence, including missing attachments. When you create a reviewed-scope evidence packet, check the included records and the status marked on the output. Saving or exporting the packet is not filing or service.</li>
  </ol>
  <figure class="v10-shot"><a href="{{ '/assets/v10-preview/timeline-review.png' | relative_url }}"><img src="{{ '/assets/v10-preview/timeline-review.png' | relative_url }}" width="1920" height="1080" loading="lazy" alt="The timeline correction and its supporting passage in a fictional matter"></a><figcaption>Check a timeline correction against the linked passage and review its provenance before relying on it.</figcaption></figure>
</section>

<section id="draft" class="v10-block">
  <p class="v10-eyebrow">05 · Prepare a working draft</p>
  <h2>Follow the review through the exact revision</h2>
  <ol>
    <li>Start in the document workspace from a selected source or a working document. When editing a Word document, use tracked changes and comments to preserve the original and make proposed edits visible.</li>
    <li>If you use a guided form, review the source and version before accepting suggested fields. Verify each field yourself. A saved form session can be reopened; it is still a working copy.</li>
    <li>Before requesting a filing copy, inspect the checklist and any blockers. Trusted review is bound to the exact revision and evidence. The tested download flow asks for the reviewer credential again and rechecks the sources before returning the approved bytes.</li>
  </ol>
  <p>The workbench does not file, serve, or transmit papers to a court. Do not treat a draft, export, or generated answer as legal advice.</p>
  
</section>

<section id="boundaries" class="v10-block">
  <p class="v10-eyebrow">06 · Privacy and release boundaries</p>
  <h2>Choose when to leave the local workspace</h2>
  <p>Use the local privacy and matter controls before importing records. Outside links and optional model setup are explicit actions. The fictional browser checks observed no external requests; that does not establish offline operation after an MSIX installation. Windows certification, installed upgrade, and installed offline checks remain separate.</p>
  <p>Visit <a href="https://forourchildrenandfamilies.org/" rel="noreferrer">ForOurChildrenAndFamilies.org</a> for the project’s public resources. The workbench is independent of the Maine Judicial Branch.</p>
  <div class="v10-grid">
    <figure class="v10-shot"><a href="{{ '/assets/v10-preview/stand-up.png' | relative_url }}"><img src="{{ '/assets/v10-preview/stand-up.png' | relative_url }}" width="1920" height="1080" loading="lazy" alt="The seven-part STAND UP guide with its first section open and links to matter and privacy tools"></a><figcaption>Use the seven STAND UP steps to find records, sources, hearing, filing-review, and safety tools.</figcaption></figure>
    <figure class="v10-shot"><a href="{{ '/assets/v10-preview/founder-letter.png' | relative_url }}"><img src="{{ '/assets/v10-preview/founder-letter.png' | relative_url }}" width="1920" height="1080" loading="lazy" alt="The workbench’s founder letter describing why the project was built for Maine families"></a><figcaption>Read why the workbench was built and how it connects to For Our Children and Families.</figcaption></figure>
  </div>
</section>
</div>
</div>
