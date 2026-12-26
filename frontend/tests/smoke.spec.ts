import { expect, test } from "@playwright/test";

test("dashboard loads with calendar + RAG panels", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Calendar Intelligence" })).toBeVisible();
  await expect(page.getByLabel("Search series")).toBeVisible();
  await expect(page.getByRole("heading", { name: /Latest 5 updates per source/ })).toBeVisible();
  await expect(page.getByRole("heading", { name: /cited RAG/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Filter" })).toBeVisible();
});
