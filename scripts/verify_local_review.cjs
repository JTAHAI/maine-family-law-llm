// Only invoked against the test-owned loopback app and fictional data.
const assert = require('node:assert/strict');
const {chromium} = require(require('node:path').join(process.env.MFL_PROOF_NODE_MODULES, 'playwright'));
const base = process.argv[2];
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);

(async () => {
  const browser = await chromium.launch({channel:'msedge', headless:true,
    args:['--disable-background-networking', '--disable-component-update']});
  const watchdog = setTimeout(() => browser.close(), 180000);
  try {
    const context = await browser.newContext({serviceWorkers:'block', viewport:{width:1550,height:1040}});
    const external = [], errors = [];
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin === base) return route.continue();
      external.push(url.origin);
      return route.abort();
    });
    await context.addInitScript(() => localStorage.setItem('mfl-onboarding-complete','true'));
    const page = await context.newPage();
    page.setDefaultTimeout(16000);
    let keptForm = false;
    page.on('dialog', async d => {
      if (d.type() === 'confirm' && d.message().includes('Discard unsaved form entries')) {
        keptForm = true;
        await d.dismiss();
      } else await d.accept();
    });
    page.on('pageerror', e => { errors.push(e.message); console.error(e.message); });
    page.on('response', r => {
      if (r.status() >= 400) console.log('HTTP',r.status(),new URL(r.url()).pathname.slice(0,48));
    });
    const el = selector => page.locator(selector);
    const click = selector => el(selector).click();
    const fill = (selector, value) => el(selector).fill(value);
    async function command(label) {
      await page.keyboard.press('Control+k');
      await fill('#command-search',label);
      await el('#command-list').getByText(label,{exact:true}).first().click();
    }
    async function post(selector, suffix) {
      const response = page.waitForResponse(r => new URL(r.url()).pathname.endsWith(suffix)
        && ['POST','PATCH'].includes(r.request().method()));
      await click(selector);
      const r = await response;
      const payload = await r.json();
      assert.ok(r.ok(), suffix + ': ' + (payload.detail || r.status()));
      assert.notEqual(payload.filing_ready, true);
      return payload;
    }
    try {
      await page.goto(base, {waitUntil:'domcontentloaded'});
      assert.equal(await el('body').getAttribute('data-production-ui'), 'workbench');
      await page.waitForFunction(() => document.querySelector('#corpus-select')?.value);
      console.log('PASS cold workbench and active matter');
      if (process.argv[3] === 'reopen') {
        await command('Open Evidence & tools');
        await click('[data-drawer-tab="evidence"]');
        for (const [name, expected] of [['Download chronology','2026-01-12'],['Download claim review','needs_more_context']]) {
          const downloading = page.waitForEvent('download');
          await page.getByRole('button', {name, exact:true}).click();
          const content = require('node:fs').readFileSync(await (await downloading).path(), 'utf8');
          assert.ok(content.includes(expected), name);
        }
        await click('#claims-list');
        await el('#claim-disposition-result button').filter({hasText:'needs_more_context'}).first().click();
        await el('#claim-disposition-result [data-claim-source-kind]').first().click();
        await el('#record-inspector').waitFor();
        await click('#record-inspector-close');
        await page.keyboard.press('Escape');
        await command('Open workspace tabs');
        await el('.document-workspace-list-item').first().click();
        await page.waitForFunction(() => document.querySelector('#document-workspace-editor').value.includes('original schedule'));
        assert.deepEqual(errors, []);
        assert.deepEqual(external, []);
        console.log('PASS frozen restart, claim source resolution and unmodified original draft');
        return;
      }
      await command('Open Evidence & tools');
      await click('[data-drawer-tab="evidence"]');
      await post('#timeline-build-events','/timeline/build');
      await click('#timeline-correction-result button:first-of-type');
      await el('#timeline-correction-result blockquote').waitFor();
      await fill('#timeline-correction-date','2026-01-12');
      await fill('#timeline-correction-reason','Fictional correction proposal');
      await click('#timeline-correction-save');
      await el('#timeline-accept').waitFor();
      await fill('#timeline-correction-reason','Checked the fictional record');
      await click('#timeline-accept');
      await el('#timeline-correction-result').getByText(/2026-01-12/).first().waitFor();
      const id = await el('#timeline-correction-source-id').inputValue();
      console.log('PASS proposal and decision');
      await fill('#claim-disposition-statement','The sender alleges a payment.');
      await fill('#claim-disposition-record-ids',id);
      await post('#claim-disposition-create','/evidence/claims');
      await el('#claim-disposition-status').selectOption('needs_more_context');
      await fill('#claim-disposition-notes','Check the fictional timing.');
      await post('#claim-disposition-review','/review');
      await click('#claims-list');
      await el('#claim-disposition-result button').filter({hasText:'needs_more_context'}).first().click();
      await el('#claim-disposition-result strong').first().waitFor();
      await el('#claim-disposition-result [data-claim-source-kind]').first().click();
      await el('#record-inspector').waitFor();
      await click('#record-inspector-close');
      console.log('PASS claim review and reopen');
      await click('#attachment-coverage-refresh');
      await el('#attachment-coverage-result').getByText(/^Review reference:/).first().click();
      await post('#attachment-coverage-create','/attachment-coverage');
      await el('#attachment-coverage-result').getByText(/^Inspect .*receipt/i).first().click();
      await el('#attachment-coverage-result').getByText('Use as proposed match').first().click();
      await fill('#attachment-coverage-notes','Checked fictional receipt against message.');
      await post('#attachment-coverage-review','/review');
      const file = page.waitForEvent('download');
      await click('#attachment-checklist');
      const checklist = require('node:fs').readFileSync(await (await file).path(),'utf8');
      assert.match(checklist,/located/i);
      console.log('PASS search, inspect, link and download checklist');
      await page.keyboard.press('Escape');
      await command('Open whole-matter command center');
      await el('#matter-command-center-variant').selectOption('full');
      await el('#matter-command-center-approved').check();
      await post('#matter-command-center-freeze','/review-snapshot');
      await post('#matter-command-center-build','/evidence-packet');
      const packetFile = page.waitForEvent('download');
      await el('[data-packet-actions]').getByText('Download JSON').first().click();
      const packet = JSON.parse(require('node:fs').readFileSync(await (await packetFile).path(),'utf8'));
      assert.equal(packet.review_required,true);
      assert.equal(packet.variant,'full');
      assert.equal(packet.included_records.length, 5);
      assert.equal(packet.work_product_record_count, packet.work_product.records.length);
      assert.equal(packet.work_product_record_count + packet.work_product_unprocessed_count, 5);
      assert.ok(packet.included_records.every(row => /^[a-f0-9]{64}$/.test(row.source_hash)));
      console.log('PASS snapshot and reviewed-scope packet');
      const word = el('.matter-command-center-record').filter({hasText:'fictional-schedule.docx'}).first();
      await word.locator('[data-import-frozen-record]').click();
      await el('#document-workspace').waitFor();
      await page.waitForFunction(() => document.querySelector('#document-workspace-editor').value.includes('original schedule'));
      await click('[data-document-stage="word"]');
      await click('#document-workspace-docx-load');
      await fill('#document-workspace-docx-find','blue');
      await fill('#document-workspace-docx-text','green');
      const revised = await post('#document-workspace-docx-apply','/docx/tracked-edit');
      assert.ok(revised.tracked_changes && revised.original_preserved);
      const output = page.waitForEvent('download');
      await click('#document-workspace-docx-result a');
      const tracked = await output;
      const data = require('node:fs').readFileSync(await tracked.path());
      assert.equal(require('node:crypto').createHash('sha256').update(data).digest('hex'),revised.sha256);
      await tracked.saveAs(require('node:path').join(process.env.MFL_REVIEW_DOWNLOAD_DIR, 'tracked.docx'));
      await el('#document-workspace-docx-action').selectOption('add_comment');
      await fill('#document-workspace-docx-text','Confirm the fictional schedule.');
      const comment = await post('#document-workspace-docx-apply','/docx/tracked-edit');
      assert.ok(comment.original_preserved && comment.review_required && !comment.tracked_changes);
      const copyLink = el('#document-workspace-docx-result a');
      await page.waitForFunction(url => document.querySelector('#document-workspace-docx-result a')?.href.endsWith(url),
        comment.download_url);
      const commented = page.waitForEvent('download');
      await copyLink.click();
      const fileWithComment = await commented;
      const annotated = require('node:fs').readFileSync(await fileWithComment.path());
      assert.equal(require('node:crypto').createHash('sha256').update(annotated).digest('hex'), comment.sha256);
      await fileWithComment.saveAs(require('node:path').join(process.env.MFL_REVIEW_DOWNLOAD_DIR, 'commented.docx'));
      console.log('PASS Word import, edit, comment and hash-verified downloads');
      await click('[data-document-stage="findings"]');
      await click('[data-findings-form-source="form-fm-001"]');
      await el('#source-preview-body').getByText(/Plaintiff: Defendant:/).first().waitFor();
      await click('#source-preview-close');
      await el('[data-findings-form-id="FM-001"]').check();
      await el('#findings-forms-approved').check();
      await el('#guided-form-session-confirm').check();
      await post('#guided-form-session-start','/forms/session');
      await fill('[data-findings-field="plaintiff_name"]','Fictional Marigold');
      await click('#document-workspace-new');
      assert.equal(keptForm, true);
      assert.equal(await el('[data-findings-field="plaintiff_name"]').inputValue(), 'Fictional Marigold');
      const session = await el('#guided-form-session-id').inputValue();
      await post('#guided-form-session-save',session);
      const validation = await post('#guided-form-session-validate','/validate');
      assert.ok(validation.validation.forms[0].missing_required_fields.length);
      await page.reload({waitUntil:'domcontentloaded'});
      await command('Open workspace tabs');
      await el('.document-workspace-list-item').first().click();
      await click('[data-document-stage="findings"]');
      await el('#guided-form-saved').selectOption(session);
      await click('#guided-form-session-load');
      await page.waitForFunction(() => document.querySelector('[data-findings-field="plaintiff_name"]')?.value === 'Fictional Marigold');
      await el('#guided-form-session-confirm').check();
      await post('#guided-form-session-generate','/generate');
      const form = page.waitForEvent('download');
      await click('#guided-form-session-download');
      const copy = require('node:fs').readFileSync(await (await form).path(),'utf8');
      for (const marker of ['Fictional Marigold','Review required','07/2026']) assert.ok(copy.includes(marker));
      console.log('PASS fictional form validation, reload, resume and working-copy download');
      assert.deepEqual(errors, []);
      assert.deepEqual(external, []);
    } catch (e) {
      console.error('Workspace status', await el('#timeline-correction-result,#claim-disposition-result,#attachment-coverage-result,#matter-command-center-status,#guided-form-session-result,#document-workspace-status').allTextContents().then(a=>a.map(t=>t.slice(0,135))));
      throw e;
    }
  } finally {
    clearTimeout(watchdog);
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
