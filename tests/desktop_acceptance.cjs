// Launched by desktop_acceptance.py with a fresh profile and the Hermes checkout as cwd.
const assert = require('node:assert/strict')
const path = require('node:path')
const { createRequire } = require('node:module')

async function checkSettings(page, expect) {
  const text = value => page.getByText(value, { exact: true }).first()
  const scope = page.getByRole('combobox', { name: 'Settings for' })
  const block = page.getByRole('switch', { name: 'Block Main-Model Self-Answering' })
  const budget = page.getByLabel('Advisor time budget (seconds)')
  const select = async (selector, option) => {
    await selector.click()
    await page.getByRole('option', { name: option, exact: true }).click()
    await expect(selector).toHaveText(option)
  }

  const failedBoot = page.getByText("Hermes couldn't start", { exact: true }).first()
  await expect(text('MoA ready').or(failedBoot).first()).toBeVisible({ timeout: 75000 })
  await expect(failedBoot).toHaveCount(0)
  await text('MoA ready').click()
  await expect(scope).toHaveText('Profile defaults')
  await expect(text('125 / 950 ms')).toBeVisible()
  await expect(text('Estimate $0.012345 (1/2 priced)')).toBeVisible()
  await expect(page.getByText(/lab · 1 attempt · Required .*1\/1/)).toBeVisible()
  const run = page.locator('details > summary').filter({ hasText: 'lab' })
  await run.click()
  await expect(page.getByText(/Planned wait 10 s · actual 10.25 s/)).toBeVisible()
  for (const period of ['Today', '30 days', '90 days', '7 days']) {
    await text(period).click()
    await expect(text('125 / 950 ms')).toBeVisible()
  }
  await expect(text('125 / 950 ms')).toBeVisible()
  await select(page.getByRole('combobox').filter({ hasText: /All models|mock:beta/ }), 'mock:beta')
  await expect(page.getByText(/Success 0%.*125 ms/)).toHaveCount(0)
  await expect(page.getByText(/Success 100%.*950 ms/)).toBeVisible()
  console.log('PASS status chip, time window, model filter, measured latency and partial pricing')

  await select(scope, 'careful')
  await expect(block).toBeChecked()
  await block.click()
  await expect(block).not.toBeChecked()
  await expect(text('Custom settings · Block Main-Model Self-Answering')).toBeVisible()
  await select(scope, 'lab')
  await expect(block).toBeChecked()
  await select(scope, 'Profile defaults')
  await expect(block).toBeChecked()
  const count = page.getByLabel('Total Attempts per Advisor', { exact: true })
  await count.fill('3')
  await count.press('Enter')
  await expect(page.getByText(/lab · 3 attempts/)).toBeVisible()
  await text('Backup and cache settings').click()
  await page.getByRole('switch', { name: 'Smart Adaptive Advisor Fan-Out' }).click()
  const keepalive = page.getByLabel('Prefix-Cache Keepalive (seconds)')
  await keepalive.fill('180')
  await keepalive.locator('..').getByRole('button', { name: 'Save' }).click()
  await expect(keepalive.locator('..').getByRole('button', { name: 'Save' })).toBeDisabled()
  await count.fill('4')
  await text('Run Health Check').click()
  await expect(count).toBeEnabled()
  await expect(count).toHaveValue('4')
  await count.fill('3')
  console.log('PASS retry count, keepalive, draft retention and scheduled vs measured waits')
  const save = budget.locator('..').getByRole('button', { name: 'Save' })
  await budget.fill('17')
  await expect(save).toBeEnabled()
  await budget.press('Enter')
  await expect(save).toBeDisabled()
  await select(scope, 'careful')
  await expect(budget).toHaveValue('17')
  await expect(block).not.toBeChecked()
  await select(scope, 'Profile defaults')
  await text('Tiếng Việt').click()
  await expect(page.getByRole('combobox', { name: 'Áp dụng cho' })).toHaveText('Thiết lập chung')
  await expect(text('Hiệu quả cố vấn')).toBeVisible()
  await expect(page.getByText(/lab · tối đa 3 lần gọi/)).toBeVisible()
  const cooldown = page.getByLabel('Tạm nghỉ mô hình lỗi liên tiếp (giây)')
  await cooldown.fill('23')
  await cooldown.press('Enter')
  await expect(cooldown.locator('..').getByRole('button', { name: 'Lưu' })).toBeDisabled()
  await text('Kiểm tra sức khỏe').click()
  await expect(text('English')).toBeEnabled()
  console.log('PASS preset isolation, inheritance, Vietnamese and Doctor')

  await page.reload({ waitUntil: 'domcontentloaded' })
  await expect(text('MoA sẵn sàng')).toBeVisible({ timeout: 30000 })
  await expect(page.getByRole('combobox', { name: 'Áp dụng cho' })).toHaveText('Thiết lập chung')
  await text('English').click()
  await select(scope, 'careful')
  await expect(budget).toHaveValue('17')
  await expect(block).not.toBeChecked()
  await text('Restore defaults').click()
  await text('Cancel').click()
  await expect(block).not.toBeChecked()
  await text('Restore defaults').click()
  await text('Reset this preset').click()
  await expect(block).toBeChecked()
  await expect(text('Restore defaults')).toHaveCount(0)
  await text('Re-verify Gate').click()
  await expect(text('MoA ready')).toBeVisible()
  await expect(page.getByText(/9\/9 seams/)).toBeVisible()
  console.log('PASS reload, cancel reset, confirmed reset and live hook check')

  await text('Test protection offline').click()
  const status = page.getByRole('status').filter({ hasText: /passed.*skipped|Check failed/ })
  await expect(status).toContainText(/[1-9]\d* passed.*\d+ skipped/, { timeout: 100000 })
  assert.ok(await page.evaluate(() => document.body.scrollWidth <= innerWidth))
  console.log('PASS offline check', await status.innerText())
}

async function run() {
  const env = process.env
  assert.ok(env.HERMES_HOME && env.HERMES_HOME === env.HERMES_TEST_ISOLATION)
  assert.equal(env.HERMES_DESKTOP_ISOLATED_BACKEND, '1')
  const desktop = process.cwd()
  const fromDesktop = createRequire(path.join(desktop, 'package.json'))
  const { _electron, expect } = fromDesktop('@playwright/test')
  const args = [desktop, '--user-data-dir=' + env.HERMES_DESKTOP_USER_DATA_DIR, '--disable-gpu',
    '--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1']
  if (process.platform === 'linux') args.push('--no-sandbox')
  const app = await _electron.launch({ executablePath: fromDesktop('electron'), cwd: desktop, args, env })
  const errors = []
  try {
    const page = await app.firstWindow()
    if (process.platform !== 'linux') {
      await app.evaluate(({ BrowserWindow }) => {
        for (const window of BrowserWindow.getAllWindows()) window.hide()
      })
    }
    page.on('pageerror', error => errors.push(error.message))
    page.setDefaultTimeout(15000)
    const composer = page.locator('[data-slot="composer-root"] [contenteditable="true"]').first()
    await composer.waitFor({ state: 'visible', timeout: 75000 })
    await page.evaluate(() => localStorage.setItem('hermes.desktop.pluginDecisions.v2', JSON.stringify({ 'true-moa': true })))
    await page.reload({ waitUntil: 'domcontentloaded' })
    await checkSettings(page, expect.configure({ timeout: 15000 }))
    assert.deepEqual(errors, [])
  } catch (error) {
    for (const page of app.windows()) {
      const body = await page.locator('body').innerText({ timeout: 2000 }).catch(() => '')
      console.error('Desktop fixture', body.slice(0, 650), errors.slice(-3))
    }
    throw error
  } finally {
    await app.close()
  }
}

run().catch(error => {
  console.error(error.message)
  process.exitCode = 1
})
