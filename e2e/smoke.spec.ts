import { test, expect } from '@playwright/test';
test('chromium launches', async ({ page }) => {
  await page.setContent('<label for=e>Email</label><input id=e>');
  await page.getByLabel('Email').fill('x@y.z');
  await expect(page.getByLabel('Email')).toHaveValue('x@y.z');
});
