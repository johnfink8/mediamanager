import { test, expect } from "@playwright/test";

test.describe("smoke: active items", () => {
    test("Movies page renders seeded movies", async ({ page }) => {
        await page.goto("/movies");
        await expect(
            page.getByText("Playwright Test Movie One").first()
        ).toBeVisible({ timeout: 15_000 });
        await expect(
            page.getByText("Playwright Test Movie Two").first()
        ).toBeVisible();
    });

    test("TV page renders seeded shows", async ({ page }) => {
        await page.goto("/tv");
        await expect(
            page.getByText("Playwright Test Show One").first()
        ).toBeVisible({ timeout: 15_000 });
        await expect(
            page.getByText("Playwright Test Show Two").first()
        ).toBeVisible();
    });

    test("sidebar nav switches between Movies and TV", async ({ page }) => {
        await page.goto("/movies");
        await page
            .getByText("Playwright Test Movie One")
            .first()
            .waitFor({ timeout: 15_000 });
        await page.locator(".sidebar").getByRole("button", { name: "TV" }).click();
        await expect(
            page.getByText("Playwright Test Show One").first()
        ).toBeVisible({ timeout: 15_000 });
    });

    test("active items show + Add / Defer / Ignore buttons", async ({
        page,
    }) => {
        await page.goto("/movies");
        await page
            .getByText("Playwright Test Movie One")
            .first()
            .waitFor({ timeout: 15_000 });
        await expect(
            page.getByRole("button", { name: "+ Add" }).first()
        ).toBeVisible();
        await expect(
            page.getByRole("button", { name: "Defer" }).first()
        ).toBeVisible();
        await expect(
            page.getByRole("button", { name: "Ignore" }).first()
        ).toBeVisible();
    });
});

test.describe("smoke: history section", () => {
    test("history page shows ignored movies by default", async ({ page }) => {
        await page.goto("/history");
        await expect(page.getByText("Dismissed Test Movie")).toBeVisible({
            timeout: 15_000,
        });
        await expect(page.getByText("Added Test Movie")).toBeVisible();
    });

    test("history page shows correct decision chips for movies", async ({
        page,
    }) => {
        await page.goto("/history");
        await page.getByText("Dismissed Test Movie").waitFor({ timeout: 15_000 });
        await expect(
            page.locator(".decision-tag.ignored").first()
        ).toBeVisible();
        await expect(page.locator(".decision-tag.added").first()).toBeVisible();
    });

    test("TV type filter shows ignored TV shows", async ({ page }) => {
        await page.goto("/history");
        await page
            .locator(".toolbar")
            .getByRole("button", { name: "TV" })
            .click();
        await expect(page.getByText("Dismissed Test Show")).toBeVisible({
            timeout: 15_000,
        });
        await expect(page.getByText("Added Test Show")).toBeVisible();
    });

    test("decision filter hides non-matching items", async ({ page }) => {
        await page.goto("/history");
        await page.getByText("Dismissed Test Movie").waitFor({ timeout: 15_000 });
        await page
            .locator(".toolbar")
            .getByRole("button", { name: "Added" })
            .click();
        await expect(page.getByText("Added Test Movie")).toBeVisible();
        await expect(page.getByText("Dismissed Test Movie")).not.toBeVisible();
    });

    test("toggle button flips decision status", async ({ page }) => {
        await page.goto("/history");
        await page.getByText("Dismissed Test Movie").waitFor({ timeout: 15_000 });
        const row = page.locator("tr", {
            has: page.getByText("Dismissed Test Movie"),
        });
        await row.getByRole("button", { name: "Mark added" }).click();
        await expect(row.locator(".decision-tag")).toHaveText("Added", {
            timeout: 5_000,
        });
        // restore
        await row.getByRole("button", { name: "Mark ignored" }).click();
        await expect(row.locator(".decision-tag")).toHaveText("Ignored", {
            timeout: 5_000,
        });
    });
});

test.describe("smoke: GraphQL API", () => {
    test("items query returns active items", async ({ request }) => {
        const response = await request.post("/graphql", {
            data: { query: `{ items { nodes { id type title } } }` },
        });
        expect(response.ok()).toBeTruthy();
        const body = await response.json();
        expect(body.data.items.nodes.length).toBeGreaterThan(0);
    });

    test("historicalItems query returns decided items with createdAt", async ({
        request,
    }) => {
        const response = await request.post("/graphql", {
            data: {
                query: `{ historicalItems(itemType: "mv", limit: 10, offset: 0) { nodes { id title added createdAt } } }`,
            },
        });
        expect(response.ok()).toBeTruthy();
        const body = await response.json();
        expect(body.data.historicalItems.nodes.length).toBeGreaterThan(0);
    });
});

test("an unavailable curator note keeps the verdict and stops polling", async ({ page }) => {
    await page.clock.install();
    let queries = 0;
    page.on("request", (request) => {
        if (request.url().endsWith("/graphql") && request.postData()?.includes("ItemListQuery")) queries++;
    });
    await page.goto("/movies");
    const card = page.locator("article").filter({ hasText: "Playwright Test Movie One" });
    await expect(card.getByText("Curator note unavailable")).toBeVisible();
    await expect(card.getByText("Worth a look")).toBeVisible();
    await card.getByText("Why this recommendation?").click();
    await expect(card.getByText("Original evidence")).toBeVisible();
    expect(queries).toBeGreaterThan(0);
    const before = queries;
    await page.clock.fastForward(125000);
    await page.waitForLoadState("networkidle");
    expect(queries).toBe(before);
});

test("Accept all recommended ignores unlikely titles and keeps unassessed ones", async ({
    page,
}) => {
    await page.goto("/tv");
    const unlikely = page.getByText("Unlikely · 1");
    await expect(unlikely).toBeVisible({ timeout: 15_000 });

    await page.getByRole("button", { name: "Accept all recommended" }).click();

    await expect(page.getByText("Added 0, ignored 1")).toBeVisible();
    await expect(unlikely).not.toBeVisible();
    await expect(
        page.getByText("Playwright Test Show One").first()
    ).toBeVisible();
    await page.goto("/history");
    await page.locator(".toolbar").getByRole("button", { name: "TV" }).click();
    await expect(
        page
            .getByRole("row", { name: "Playwright Screened Show" })
            .locator(".decision-tag")
    ).toHaveText("Ignored");
});
