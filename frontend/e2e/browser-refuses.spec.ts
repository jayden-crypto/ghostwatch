import { expect, test } from "@playwright/test";

/** Browsers can refuse the clipboard and the storage: strict settings, or a page over plain http from another computer. */
const TRACE = "/executions/exe_0000000000000000000000000000000a";
const FAILED_STEP = `${TRACE}?step=stp_00000000000000000000000000000a03&detail=error`;

for (const [name, clipboard] of [
  ["refuses the clipboard", "{ writeText: () => Promise.reject(new DOMException('Not allowed', 'NotAllowedError')) }"],
  ["has no clipboard", "undefined"],
] as const) {
  test(`Copy says so when the browser ${name}`, async ({ page }) => {
    await page.addInitScript(`Object.defineProperty(navigator, "clipboard", { configurable: true, value: ${clipboard} })`);
    await page.goto(TRACE);
    await page.getByRole("button", { name: "Share" }).click({ timeout: 15_000 });
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: /^Create/ }).click();
    const created = dialog.getByTestId("created-link");
    await created.getByRole("button", { name: "Copy link" }).click();
    await expect(created.getByRole("button", { name: "Could not copy the link" })).toBeVisible();
    await expect(created.getByRole("button", { name: "Copied" })).toHaveCount(0);
  });
}

test("a step's details open and can be resized without the browser's storage", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    Object.defineProperty(window, "localStorage", {
      get() {
        throw new DOMException("Access is denied for this document.", "SecurityError");
      },
    });
  });
  await page.goto(FAILED_STEP);
  const handle = page.getByRole("separator");
  await expect(handle).toBeVisible({ timeout: 15_000 });
  const before = await handle.boundingBox();
  await handle.focus();
  await page.keyboard.press("ArrowLeft");
  await expect.poll(async () => (await handle.boundingBox())!.x).toBeLessThan(before!.x);
  expect(errors).toEqual([]);
});

test("a failed copy of an id stays visible when the mouse moves on", async ({ page }) => {
  await page.addInitScript(`Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined })`);
  await page.goto("/executions");
  const copy = page.locator("#main").getByRole("button", { name: "Copy id" }).first();
  await expect(copy).toBeAttached({ timeout: 15_000 });
  await copy.hover();
  await page.mouse.down();
  await page.mouse.up();
  await page.mouse.move(5, 5);
  // Not the ring of the focus, which shows the button too.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await expect(page.getByRole("button", { name: "Could not copy the id" })).toHaveCSS("opacity", "1");
});
