import { expect, test, type Browser, type BrowserContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const SERVER = "http://127.0.0.1:8765";
const PASSWORD = "e2e-admin-password";
const SHOTS = process.env.SK_SHOTS;

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
}

let adminCtx: Promise<BrowserContext> | null = null;

/** 管理员的会话：整个文件只登录一次（管理员登录每分钟限 5 次，每次都登录会撞上限）。 */
function admin(browser: Browser): Promise<BrowserContext> {
  adminCtx ??= (async () => {
    const ctx = await browser.newContext();
    expect((await ctx.request.post(`${SERVER}/api/admin/login`, { data: { password: PASSWORD } })).ok()).toBeTruthy();
    return ctx;
  })();
  return adminCtx;
}

/** 管理员只做准备工作（导入规则包、建局、发邀请、开局），之后不再介入。 */
async function setup(browser: Browser, players: number): Promise<{ gameId: string; invites: string[] }> {
  const req = (await admin(browser)).request;
  const text = readFileSync(fileURLToPath(new URL("../../tests/fixtures/rulepack_single.json", import.meta.url)), "utf-8");
  const v = await (await req.post(`${SERVER}/api/admin/rulepacks/import`, { data: { text } })).json();
  const g = await (
    await req.post(`${SERVER}/api/admin/games`, {
      data: {
        name: "e2e", rulepack_id: v.pack_id, rulepack_version: v.version, map_id: "demo_shibuya", scenario: "demo",
        settings: { web_search: false, kp_language: "zh" },
      },
    })
  ).json();
  const invites: string[] = [];
  for (let i = 0; i < players; i++) {
    const r = await (await req.post(`${SERVER}/api/admin/games/${g.id}/invites`, { data: { display_name: `Player${i + 1}` } })).json();
    invites.push(r.url);
  }
  return { gameId: g.id, invites };
}

async function startGame(browser: Browser, gameId: string) {
  const ctx = await admin(browser);
  const r = await ctx.request.patch(`${SERVER}/api/admin/games/${gameId}`, { data: { action: "start" } });
  expect(r.ok(), await r.text()).toBeTruthy();
}

/** 管理员手动修改：把各玩家的第一个实体放到指定坐标（米）。 */
/** 把玩家的第一个角色挪到 [x, y]，或者 [x, y, 高度, 所在建筑]（例如楼顶）。 */
async function placePlayers(browser: Browser, gameId: string, where: Record<string, [number, number] | [number, number, number, string]>) {
  const req = (await admin(browser)).request;
  const detail = await (await req.get(`${SERVER}/api/admin/games/${gameId}`)).json();
  const state = await (await req.get(`${SERVER}/api/admin/games/${gameId}/state`)).json();
  const ops: unknown[] = [];
  for (const p of detail.players as { id: string; display_name: string }[]) {
    const xy = where[p.display_name];
    const eid = (state.controls[p.id] as string[] | undefined)?.[0];
    if (!xy || !eid) continue;
    ops.push({ op: "replace", path: `/entities/${eid}/pos`, value: { x: xy[0], y: xy[1], z: xy[2] ?? 0 } });
    ops.push({ op: "replace", path: `/entities/${eid}/inside`, value: xy[3] ?? null });
  }
  const r = await req.patch(`${SERVER}/api/admin/games/${gameId}/state`, { data: { ops, note: "e2e" } });
  expect(r.ok(), await r.text()).toBeTruthy();
}

async function createCharacter(page: Page, i: number) {
  await page.getByRole("button", { name: "Draw an identity" }).click();
  await expect(page.getByText("Identity").first()).toBeVisible();
  // 先看剧本背景、选角色：从角色库里挑，或者新建（第一个人的时候库是空的）
  await expect(page.getByText("Scenario background")).toBeVisible();
  await page.getByRole("button", { name: "New character" }).click();
  const form = page.locator(".cf").first();
  await expect(form).toBeVisible();
  // 身份一节：名字、外观、职业
  await form.getByLabel("Name", { exact: true }).fill(`Hero ${i}`);
  await form.getByLabel("appearance").fill(i % 2 ? "tall, grey coat" : "short, red scarf");
  await form.getByLabel("occupation").selectOption("reporter");
  // 数值一节
  await form.locator(".cf-nav").getByRole("button", { name: /Numbers/ }).click();
  await form.getByLabel("str").fill("50");
  await form.getByLabel("dex").fill("60");
  await form.getByLabel("per").fill("40");
  await expect(page.locator(".cf-side")).toContainText("sight_radius");
  await expect(page.locator(".cf-footer")).toContainText("All filled in");
  if (i === 0) {
    // 导出 JSON，改掉名字，再导入回来：整套卡回到导出时的样子，可以撤销
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Export JSON" }).click();
    const file = await download;
    expect(file.suggestedFilename()).toBe("Hero 0.json");
    const path = await file.path();
    await form.locator(".cf-nav").getByRole("button", { name: /Identity/ }).click();
    await form.getByLabel("Name", { exact: true }).fill("Someone else");
    await page.getByTestId("sheet-import").setInputFiles(path);
    await expect(page.getByText("Imported 1 sheets.")).toBeVisible();
    await expect(form.getByLabel("Name", { exact: true })).toHaveValue("Hero 0");
    await expect(page.locator(".cf-footer")).toContainText("All filled in");
  }
  await page.getByRole("button", { name: "Submit character" }).click();
  await expect(page.getByText("Approved").first()).toBeVisible({ timeout: 20_000 });
}

async function act(page: Page, text: string) {
  // 聊天面板的 KP 会话，“行动”模式：这里只写补充说明（交给 KP 解析），不点技能
  const box = page.locator(".pl-composer");
  await box.locator("textarea").fill(text);
  await box.getByRole("button", { name: "Check time & submit" }).click();
  await expect(page.locator(".sk-echo")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator(".sk-echo")).toContainText("Estimated time 1m 0s");
  await shot(page, "play-echo");
  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.locator(".sk-echo")).toHaveCount(0);
}

test("three players create characters and play two rounds without the console", async ({ browser }) => {
  test.setTimeout(300_000);
  const { gameId, invites } = await setup(browser, 3);
  const pages: Page[] = [];
  for (const [i, url] of invites.entries()) {
    const ctx = await browser.newContext({ viewport: { width: 420, height: 860 }, locale: "en-US" });
    const page = await ctx.newPage();
    await page.goto(url);
    await expect(page).toHaveURL(new RegExp(`/g/${gameId}$`)); // 邀请链接带到这一局自己的网址
    await createCharacter(page, i);
    pages.push(page);
  }
  await shot(pages[0]!, "join-approved");
  await startGame(browser, gameId);
  // 开场在后台进行（KP 写开场、起代号），等它完成
  for (const page of pages) {
    await expect(async () => {
      await page.goto(`${SERVER}/play`);
      await expect(page.locator(".sk-statusbar")).toContainText("Your move", { timeout: 2_000 });
    }).toPass({ timeout: 60_000 });
  }
  for (const round of [1, 2]) {
    for (const [i, page] of pages.entries()) {
      await act(page, `Round ${round}: player ${i + 1} looks around the square.`);
    }
    for (const page of pages) {
      await expect(async () => {
        await page.reload();
        await expect(page.locator(".pl-msg.kp")).toHaveCount(round, { timeout: 2_000 });
      }).toPass({ timeout: 60_000 });
      // 玩家看不到回合数，只看到自己的时间和状态
      await expect(page.locator(".sk-statusbar")).toContainText("Your move");
      await expect(page.locator(".sk-statusbar")).not.toContainText("Round");
    }
  }
  await shot(pages[0]!, "play-kp");
  // 对话模式：玩家 1 在地图页向身边的 NPC 发起对话，说一句，等对方（脚本化 KP 扮演）回话，再结束
  // 身份是随机抽的，开场位置也就不同：用管理员手动修改把玩家 1 放到卖花老人（20, -30）身边，其他人放远
  await placePlayers(browser, gameId, { Player1: [20, -34], Player2: [-90, -90], Player3: [-90, -80] });
  const a = pages[0]!;
  await a.reload();
  // 地图下面“身边的人”里点“交谈”：聊天面板切到这场对话
  await a.locator(".pl-people li").first().getByRole("button", { name: "Talk", exact: true }).click();
  // 等聊天面板换到这场对话（换之前看到的还是 KP 会话的输入框）
  await expect(a.locator(".pl-conv-head")).toContainText("Talk ·", { timeout: 10_000 });
  await a.locator(".pl-composer textarea").fill("Did you see the package?");
  await a.getByRole("button", { name: "Say", exact: true }).click();
  await expect(a.locator(".pl-msgs")).toContainText("Did you see the package?");
  // NPC 的回话按长度延迟出现（模拟打字）
  await expect(a.locator(".pl-msgs .pl-msg:not(.mine)")).toHaveCount(1, { timeout: 30_000 });
  await shot(a, "play-talk");
  await a.getByRole("button", { name: "End conversation" }).click();
  await expect(a.locator(".pl-composer")).toContainText("The conversation is over.", { timeout: 10_000 });
  // 地图和聊天在同一屏
  await expect(pages[0]!.locator(".maplibregl-canvas")).toBeVisible();
  await pages[0]!.waitForTimeout(2500);
  // 整页截图会改变视口，WebGL 画布在那一刻是空的；只截地图元素
  if (SHOTS) await pages[0]!.locator(".sk-map").screenshot({ path: `${SHOTS}/play-map.png` });
  // 地图左下角的操作面板：打开视觉范围的开关画出圆罩；“?”显示操作说明
  {
    const p0 = pages[0]!;
    const panel = p0.locator(".pl-map-panel");
    await expect(panel).toBeVisible();
    // 面板里的东西不能把它撑出滚动条（开关里透明的 checkbox 曾经比开关宽）
    const overflow = () => panel.evaluate((el) => [el.scrollWidth - el.clientWidth, el.scrollHeight - el.clientHeight]);
    expect(await overflow()).toEqual([0, 0]);
    const sw = panel.locator(".sk-toggle-sight input").first();
    // 视觉要有视线：打开开关时向服务器要按楼和楼层算好的看得到的地面
    const view = p0.waitForResponse((r) => r.url().includes("/api/viewshed") && r.ok());
    await sw.check();
    await expect(sw).toBeChecked();
    const area = (await (await view).json()) as { slabs: { base: number; top: number }[] };
    expect(area.slabs.length).toBeGreaterThan(1); // 按高度切成好几层
    // 桌面宽度：地图占左边一大块，下面身边的人那一栏只按内容高
    await p0.setViewportSize({ width: 1400, height: 900 });
    await p0.waitForTimeout(2000);
    if (SHOTS) await p0.screenshot({ path: `${SHOTS}/play-panel-desk.png` });
    if (SHOTS) {
      // 对着自己的角色放大：看清视觉区域被楼挡掉的形状
      const me = await p0.locator(".sk-marker-own").first().boundingBox();
      if (me) {
        await p0.mouse.move(me.x + me.width / 2, me.y + me.height + 4);
        for (let i = 0; i < 4; i++) {
          await p0.mouse.wheel(0, -400);
          await p0.waitForTimeout(400);
        }
        await p0.waitForTimeout(1500);
        await p0.locator(".sk-map").screenshot({ path: `${SHOTS}/play-sight-zoom.png` });
      }
    }
    await p0.setViewportSize({ width: 420, height: 860 });
    // 深色模式下开关也要看得出是左右拨的（关着的轨道不能和面板一个颜色）
    await p0.emulateMedia({ colorScheme: "dark" });
    if (SHOTS) await panel.screenshot({ path: `${SHOTS}/play-panel-dark.png` });
    await p0.emulateMedia({ colorScheme: "light" });
    if (SHOTS) await panel.screenshot({ path: `${SHOTS}/play-panel-light.png` });
    await panel.getByRole("button", { name: "?" }).click();
    await expect(panel.locator(".pl-mp-help-list")).toBeVisible();
    await p0.waitForTimeout(1500);
    if (SHOTS) await p0.locator(".pl-left").screenshot({ path: `${SHOTS}/play-panel.png` });
    await panel.getByRole("button", { name: "?" }).click();
    await expect(panel.locator(".pl-mp-help-list")).toHaveCount(0);
    await sw.uncheck();
  }
  // 地图上点两处：第一处设成“路径点”，第二处设成“终点”；行动列表两条，第二段从路径点出发（问过服务器），地图上两个停靠点
  {
    // 每次点之前重新量地图的位置：行动列表多了一行，地图会跟着挪
    const clickMap = async (fx: number, fy: number) => {
      await a.locator(".maplibregl-canvas").scrollIntoViewIfNeeded();
      const box = await a.locator(".maplibregl-canvas").boundingBox();
      if (!box) throw new Error("no canvas");
      await a.mouse.click(box.x + box.width * fx, box.y + box.height * fy);
    };
    await clickMap(0.25, 0.45);
    await a.getByRole("button", { name: "Waypoint", exact: true }).click();
    await expect(a.locator(".pl-plan-item").first()).toContainText("(waypoint)");
    const second = a.waitForRequest((r) => r.url().endsWith("/api/route") && JSON.stringify(r.postDataJSON()).includes('"start":{'));
    await clickMap(0.85, 0.6);
    await a.getByRole("button", { name: "Destination", exact: true }).click();
    await second; // 第二段从路径点出发
    await expect(a.locator(".pl-plan-item")).toHaveCount(2);
    await a.waitForTimeout(1000);
    await a.locator(".maplibregl-canvas").scrollIntoViewIfNeeded();
    await expect(a.locator(".sk-route-stop")).toHaveCount(2); // 两个停靠点的标记
    if (SHOTS) await a.locator(".sk-map").screenshot({ path: `${SHOTS}/play-route.png` });
    for (let i = 0; i < 2; i++) await a.locator(".pl-plan-item").first().getByRole("button", { name: "Remove" }).click();
    await expect(a.locator(".pl-plan-item")).toHaveCount(0);
  }
  // 吸附到路：打开后鼠标停在路旁边，先显示虚化的图钉（落在路上）；点下去图钉就在那里，
  // 设为目的地发的是这一点，不是整条路（整条路会被换成路的一头，和点的地方差很远）
  {
    await a.locator(".pl-mp-snap input").check();
    await a.locator(".maplibregl-canvas").scrollIntoViewIfNeeded();
    // 拉近到街道的尺度（路在画面上只有几像素宽，正是容易点歪的时候）
    await a.locator(".sk-map-canvas").evaluate((el) => {
      const m = (el as HTMLElement & { skMap?: { getCenter: () => unknown; jumpTo: (o: unknown) => void } }).skMap!;
      m.jumpTo({ center: m.getCenter(), zoom: 18, pitch: 50 });
    });
    await a.waitForTimeout(1500);
    const box = (await a.locator(".maplibregl-canvas").boundingBox())!;
    // 画面中间一带找一处路，鼠标放到它旁边 12 像素
    const spot = await a.locator(".sk-map-canvas").evaluate((el) => {
      type M = { querySourceFeatures: (id: string, o: unknown) => { geometry: { type: string; coordinates: number[][] } }[]; project: (ll: number[]) => { x: number; y: number }; getCanvas: () => HTMLCanvasElement };
      const m = (el as HTMLElement & { skMap?: M }).skMap!;
      const c = m.getCanvas();
      const w = c.clientWidth;
      const h = c.clientHeight;
      for (const f of m.querySourceFeatures("features", { filter: ["==", ["get", "kind"], "road"] })) {
        if (f.geometry.type !== "LineString") continue;
        const cs = f.geometry.coordinates;
        for (let i = 1; i < cs.length; i++) {
          const a = m.project(cs[i - 1]!);
          const b = m.project(cs[i]!);
          const len = Math.hypot(b.x - a.x, b.y - a.y);
          // 两头都在画面附近（伸到相机背后的段换成屏幕坐标是乱的），沿着这段找一个落在画面中间一带的点
          const near = (q: { x: number; y: number }) => q.x > -w && q.x < 2 * w && q.y > -h && q.y < 2 * h;
          if (len < 20 || !near(a) || !near(b)) continue;
          for (let k = 1; k < 10; k++) {
            const x = a.x + ((b.x - a.x) * k) / 10;
            const y = a.y + ((b.y - a.y) * k) / 10;
            const sx = x - ((b.y - a.y) / len) * 12;
            const sy = y + ((b.x - a.x) / len) * 12;
            // 鼠标那一点上面不能盖着名牌、地点名字（那里点了是选人、选地点）
            const r = c.getBoundingClientRect();
            const clear = document.elementFromPoint(r.left + sx, r.top + sy) === c;
            if (clear && x > w * 0.3 && x < w * 0.7 && y > h * 0.35 && y < h * 0.75) return { x: sx, y: sy };
          }
        }
      }
      return null;
    });
    expect(spot).not.toBeNull();
    await a.mouse.move(box.x + spot!.x, box.y + spot!.y);
    const ghost = a.locator(".sk-pin-ghost");
    await expect(ghost).toBeVisible();
    const g = (await ghost.boundingBox())!;
    if (SHOTS) await a.locator(".sk-map").screenshot({ path: `${SHOTS}/play-snap-ghost.png` });
    await a.mouse.click(box.x + spot!.x, box.y + spot!.y);
    const pin = a.locator(".sk-pin:not(.sk-pin-ghost)");
    await expect(pin).toBeVisible();
    const p = (await pin.boundingBox())!;
    expect(Math.abs(p.x - g.x) + Math.abs(p.y - g.y)).toBeLessThan(2); // 看到的就是点下去的
    await expect(a.locator(".pl-pick-head")).toContainText("Road");
    const route = a.waitForRequest((r) => r.url().endsWith("/api/route"));
    await a.getByRole("button", { name: "Destination", exact: true }).click();
    const sent = JSON.stringify((await route).postDataJSON());
    expect(sent).toContain('"point"');
    expect(sent).not.toContain('"feature"');
    if (SHOTS) await a.locator(".sk-map").screenshot({ path: `${SHOTS}/play-snap-route.png` });
    await a.locator(".pl-plan-item").first().getByRole("button", { name: "Remove" }).click();
    await expect(a.locator(".pl-plan-item")).toHaveCount(0);
    await a.locator(".pl-mp-snap input").uncheck();
  }
  // 拖名牌飞上天：给玩家 1 的角色加一条会飞的技能；按住自己的名牌拖开，按着鼠标按 5 下 R（升 5 米），
  // 松手后目标名牌写着离地 5 米、服务器说要飞；点“路径点”，行动列表里多一条
  {
    const req = (await admin(browser)).request;
    const state = await (await req.get(`${SERVER}/api/admin/games/${gameId}/state`)).json();
    const detail = await (await req.get(`${SERVER}/api/admin/games/${gameId}`)).json();
    const p1 = (detail.players as { id: string; display_name: string }[]).find((p) => p.display_name === "Player1")!;
    const eid = (state.controls[p1.id] as string[])[0]!;
    const skills = (state.entities[eid].sheet.groups.skills ?? []) as unknown[];
    const wings = { name: "wings", description: "", fields: { level: 1 }, config: 'target = "self"\nenable_fly = True\nfly_altitude = 120' };
    const r = await req.patch(`${SERVER}/api/admin/games/${gameId}/state`, { data: { ops: [{ op: "add", path: `/entities/${eid}/sheet/groups/skills`, value: [...skills, wings] }], note: "e2e" } });
    expect(r.ok(), await r.text()).toBeTruthy();
    await a.reload();
    const tag = a.locator(".sk-marker-own.sk-marker-drag").first();
    await expect(tag).toBeVisible({ timeout: 15_000 });
    await a.locator(".maplibregl-canvas").scrollIntoViewIfNeeded();
    // 按住自己位置上的点拖（名牌在点的右边，点也能拖）
    const t0 = (await a.locator(".sk-ent-drag .sk-ent-dot").first().boundingBox())!;
    await a.mouse.move(t0.x + t0.width / 2, t0.y + t0.height / 2);
    await a.mouse.down();
    // 鼠标指着楼时目标名牌停在楼顶（看到的是哪里就停在哪里）：找一块鼠标下面是空地的地方（往右、往上找，左下角是地图面板）
    const ghostText = () => a.evaluate(() => document.querySelector(".sk-marker-ghost")?.textContent ?? "");
    for (const [dx, dy] of [[80, 9], [70, 60], [110, 30], [40, -60], [0, -70], [120, -40], [130, 70]] as const) {
      await a.mouse.move(t0.x + t0.width / 2 + dx, t0.y + t0.height / 2 + dy, { steps: 5 });
      if (!(await ghostText()).includes("Rooftop")) break;
    }
    expect(await ghostText()).not.toContain("Rooftop");
    // 先开始等（升到 5 米的那次请求可能在按键时就发出去了，松手后不会再发）
    const route = a.waitForResponse((x) => x.url().endsWith("/api/route") && x.ok() && JSON.stringify(x.request().postDataJSON()).includes('"z":5'));
    for (let i = 0; i < 5; i++) await a.keyboard.press("r");
    await a.mouse.up();
    const menu = a.locator(".pl-ghost-menu");
    await expect(menu).toBeVisible();
    await expect(a.locator(".sk-ghost-wrap .sk-marker-ghost")).toContainText("5 m above ground");
    const body = (await (await route).json()) as { seconds: number; fly: boolean };
    expect(body.fly).toBeTruthy();
    if (SHOTS) await a.locator(".sk-map").screenshot({ path: `${SHOTS}/play-drag-fly.png` });
    await menu.getByRole("button", { name: "Waypoint", exact: true }).click();
    await expect(menu).toHaveCount(0);
    await expect(a.locator(".pl-plan-item").first()).toContainText("(waypoint)");
    // 计划里的停靠点也能拖：拖开以后它挪到新的地方，进它的那一段重新问服务器（还是一条行动）
    const stop = a.locator(".sk-route-stop-drag").first();
    await expect(stop).toBeVisible();
    const s0 = (await stop.boundingBox())!;
    const again = a.waitForResponse((x) => x.url().endsWith("/api/route") && x.ok());
    await a.mouse.move(s0.x + s0.width / 2, s0.y + s0.height / 2);
    await a.mouse.down();
    await a.mouse.move(s0.x + s0.width / 2 + 30, s0.y + s0.height / 2 + 20, { steps: 4 });
    await a.mouse.move(s0.x + s0.width / 2 + 60, s0.y + s0.height / 2 + 40, { steps: 4 });
    await a.mouse.up();
    await again;
    await expect
      .poll(async () => {
        const b = await a.locator(".sk-route-stop-drag").first().boundingBox();
        return b ? Math.hypot(b.x - s0.x, b.y - s0.y) : 0;
      })
      .toBeGreaterThan(30);
    await expect(a.locator(".pl-plan-item")).toHaveCount(1);
    await expect(a.locator(".pl-travel")).toHaveCount(0); // 拖停靠点不算点地图
    await a.locator(".pl-plan-item").first().getByRole("button", { name: "Remove" }).click();
    await expect(a.locator(".pl-plan-item")).toHaveCount(0);
  }
  // 结盟：玩家 1 和玩家 2 站到一起（远离 NPC），1 提议，2 同意，双方都显示盟友
  await placePlayers(browser, gameId, { Player1: [20, -34], Player2: [22, -34], Player3: [-90, -90] });
  for (const p of [pages[0]!, pages[1]!]) {
    await p.reload();
  }
  // 身边是玩家 2 和卖花老人（NPC），代号看不出谁是谁：都提一次。对着 NPC 的提议一直挂着，没人回应
  const near = a.locator(".pl-people li", { has: a.getByRole("button", { name: "Talk", exact: true }) });
  // 刷新以后场景是异步加载的：先等身边的人出现再数，不然可能数到 0、一个提议也没发
  await expect(near.first()).toBeVisible({ timeout: 15_000 });
  for (let i = 0; i < (await near.count()); i++) {
    await near.nth(i).getByRole("button", { name: "Propose alliance" }).click();
    await a.waitForTimeout(300);
  }
  await expect(a.locator(".pl-alliance")).toContainText("Waiting for", { timeout: 10_000 });
  const b = pages[1]!;
  await expect(async () => {
    await b.reload();
    await expect(b.locator(".pl-alliance")).toContainText("proposes an alliance", { timeout: 2_000 });
  }).toPass({ timeout: 20_000 });
  await b.locator(".pl-alliance").getByRole("button", { name: "Accept" }).click();
  await expect(b.locator(".pl-alliance")).toContainText("Ally:", { timeout: 10_000 });
  await a.reload();
  await expect(a.locator(".pl-alliance")).toContainText("Ally:", { timeout: 10_000 });
  // 名牌：玩家 1、2 只隔 2 米、身边还有 NPC，名牌不能互相盖住，名字也不能被截断（一个字都不藏）
  await expect(a.locator(".sk-marker")).not.toHaveCount(0);
  await a.waitForTimeout(1000);
  const labels = await a.locator(".sk-marker").evaluateAll((els) =>
    els.map((el) => {
      const r = el.getBoundingClientRect();
      return { l: r.left, r: r.right, t: r.top, b: r.bottom, cut: el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1 };
    }),
  );
  expect(labels.length).toBeGreaterThanOrEqual(2);
  expect(labels.filter((x) => x.cut)).toEqual([]);
  for (let i = 0; i < labels.length; i++)
    for (let j = i + 1; j < labels.length; j++) {
      const p = labels[i]!;
      const q = labels[j]!;
      expect(p.l < q.r && q.l < p.r && p.t < q.b && q.t < p.b, `name tags ${i} and ${j} overlap`).toBeFalsy();
    }
  if (SHOTS) await a.locator(".sk-map").screenshot({ path: `${SHOTS}/play-tags.png` });
  await shot(a, "play-alliance");
  // 交通工具：玩家 1 身边放一辆他自己的车（只有他看得见）→ 开这辆 → 带盟友玩家 2 上车（2 那边点“上车”）
  // → 2 下车 → 1 停车，车停在原地、地图上只有 1 看得到
  {
    const req = (await admin(browser)).request;
    const detail = await (await req.get(`${SERVER}/api/admin/games/${gameId}`)).json();
    const p1 = (detail.players as { id: string; display_name: string }[]).find((p) => p.display_name === "Player1")!;
    const car = { c1: { kind: "car", label: "red car", owner: p1.id, pos: { x: 21, y: -34, z: 0 } } };
    const r = await req.patch(`${SERVER}/api/admin/games/${gameId}/state`, { data: { ops: [{ op: "add", path: "/vehicles", value: car }], note: "e2e" } });
    expect(r.ok(), await r.text()).toBeTruthy();
    await a.reload();
    const ride = a.locator(".pl-ride");
    await ride.getByRole("button", { name: "Drive red car" }).click();
    await expect(ride).toContainText("Driving red car (0/1 passengers)");
    await ride.getByRole("button", { name: /^Take .+ aboard$/ }).click();
    await expect(ride).toContainText("Waiting for");
    await b.reload();
    const theirs = b.locator(".pl-ride");
    await expect(theirs).toContainText("offers you a ride");
    if (SHOTS) await theirs.screenshot({ path: `${SHOTS}/play-ride-offer.png` });
    await theirs.getByRole("button", { name: "Get on" }).click();
    await expect(theirs).toContainText("Riding with");
    await expect(b.locator(".sk-marker-vehicle")).toHaveCount(0); // 别人的车看不见
    await a.reload();
    await expect(ride).toContainText("Driving red car (1/1 passengers)");
    await expect(ride.getByRole("button", { name: /^Let .+ off$/ })).toBeVisible();
    if (SHOTS) await ride.screenshot({ path: `${SHOTS}/play-ride-driving.png` });
    await theirs.getByRole("button", { name: "Get off" }).click();
    await expect(theirs).toHaveCount(0);
    await a.reload();
    await ride.getByRole("button", { name: "Park" }).click();
    await expect(ride.getByRole("button", { name: "Drive red car" })).toBeVisible();
    await expect(a.locator(".sk-marker-vehicle")).toHaveCount(1); // 自己停着的车在地图上
  }
  // 坠落：玩家 1 的角色在空中失去了飞行（管理员直接标上）→ 行动栏顶上出现红框 → 写应对、交上
  {
    const req = (await admin(browser)).request;
    const detail = await (await req.get(`${SERVER}/api/admin/games/${gameId}`)).json();
    const state = await (await req.get(`${SERVER}/api/admin/games/${gameId}/state`)).json();
    const p1 = (detail.players as { id: string; display_name: string }[]).find((p) => p.display_name === "Player1")!;
    const eid = (state.controls[p1.id] as string[])[0]!;
    const r = await req.patch(`${SERVER}/api/admin/games/${gameId}/state`, {
      data: { ops: [{ op: "add", path: "/falling", value: { [eid]: { since: 0, height: 40, response: "" } } }], note: "e2e" },
    });
    expect(r.ok(), await r.text()).toBeTruthy();
    await a.reload();
    const fall = a.locator(".pl-fall");
    await expect(fall).toContainText("is falling from 40 m!");
    await fall.locator("textarea").fill("grab the lamp post");
    await fall.getByRole("button", { name: "Submit response" }).click();
    await expect(fall).toContainText("Submitted (you can change it)");
    if (SHOTS) await fall.screenshot({ path: `${SHOTS}/play-fall.png` });
    const after = await (await req.get(`${SERVER}/api/admin/games/${gameId}/state`)).json();
    expect(after.falling[eid].response).toBe("grab the lamp post");
    const clear = await req.patch(`${SERVER}/api/admin/games/${gameId}/state`, { data: { ops: [{ op: "replace", path: "/falling", value: {} }], note: "e2e" } });
    expect(clear.ok()).toBeTruthy();
    await a.reload();
  }
  await pages[1]!.getByRole("button", { name: "Sheet" }).click();
  await expect(pages[1]!.locator(".pl-sheet-card h3")).toContainText("Hero 1");
  await shot(pages[1]!, "play-sheet");
  // 站在楼顶：视觉范围是楼顶各处看得到的空间合起来，楼顶以下也有（不是只剩上半个球）
  await placePlayers(browser, gameId, { Player1: [147.56, -61.97, 229.71, "bldg_617560918"] });
  await a.setViewportSize({ width: 1400, height: 900 });
  await a.reload();
  const roofView = a.waitForResponse((r) => r.url().includes("/api/viewshed") && r.ok(), { timeout: 60_000 });
  await a.locator(".pl-map-panel .sk-toggle-sight input").first().check();
  const rv = (await (await roofView).json()) as { slabs: { base: number; top: number }[] };
  expect(rv.slabs.some((x) => x.top <= 229.71)).toBeTruthy(); // 楼顶以下的层
  expect(rv.slabs.some((x) => x.base >= 229.71)).toBeTruthy(); // 楼顶以上的层
  // 反复开关：每次地图上都要跟着变（以前图层还在后台处理时更新会丢，第二次以后就开不了）
  const sw = a.locator(".pl-map-panel .sk-toggle-sight input").first();
  const drawn = () =>
    a.locator(".sk-map-canvas").evaluate(
      (el) => (el as HTMLElement & { skMap?: { querySourceFeatures: (id: string) => unknown[] } }).skMap?.querySourceFeatures("sight-area").length ?? -1,
    );
  await expect.poll(drawn, { timeout: 10_000 }).toBeGreaterThan(0);
  for (let i = 0; i < 3; i++) {
    await sw.uncheck();
    await expect.poll(drawn, { timeout: 10_000 }).toBe(0);
    await sw.check();
    await expect.poll(drawn, { timeout: 10_000 }).toBeGreaterThan(0);
  }
  if (SHOTS) {
    // 相机对准楼顶上的角色，从侧面低角度看：上下两半都要在；名牌挂在楼顶的高度
    const scene = (await (await a.request.get(`${SERVER}/api/scene`, { headers: { "X-SK-Game": gameId } })).json()) as {
      entities: { pos: { lon: number; lat: number } | null }[];
    };
    const pos = scene.entities[0]!.pos!;
    for (const [name, pitch, bearing] of [["play-roof-sight", 72, 30], ["play-roof-sight-2", 80, 200]] as const) {
      await a.locator(".sk-map-canvas").evaluate(
        (el, arg) => {
          const m = (el as HTMLElement & { skMap?: { jumpTo: (o: unknown) => void } }).skMap;
          m?.jumpTo({ center: [arg.lon, arg.lat], zoom: 15.6, pitch: arg.pitch, bearing: arg.bearing });
        },
        { lon: pos.lon, lat: pos.lat, pitch, bearing },
      );
      await a.waitForTimeout(2500);
      await a.locator(".sk-map").screenshot({ path: `${SHOTS}/${name}.png` });
    }
  }
});

test("admin console login and panels render", async ({ page }) => {
  await page.goto(`${SERVER}/admin`);
  await page.getByLabel("Admin password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.getByRole("button", { name: "Games" })).toBeVisible();
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole("button", { name: "Rules" }).click();
  // 规则工作台：左边目录，中间一节，右边 IDE
  await page.locator(".wb-node", { hasText: "Derived values" }).first().click();
  await expect(page.getByText("How far (in metres) this character can see others").first()).toBeVisible();
  // 新的空白规则包：引擎必需的推导值公式还是空的，不能保存
  await expect(page.locator(".wb-chip.bad")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByRole("button", { name: "Save as new version" })).toBeDisabled();
  // 公式框右边的 ⤢ 在 IDE 里打开这一段
  await page.locator(".sk-expand").first().click();
  await expect(page.locator(".wb-ide-tab")).toHaveCount(1);
  await expect(page.locator(".wb-cm .cm-content")).toBeVisible();
  // 没写完也能存草稿；草稿出现在规则包列表里
  await page.locator(".wb-node", { hasText: "World" }).first().click();
  await page.getByLabel("Name", { exact: true }).first().fill("Unfinished e2e pack");
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.locator(".wb-saved")).toContainText("Saved");
  await page.locator(".wb-pack").click();
  await expect(page.locator(".wb-pop option", { hasText: "Draft" }).first()).toBeAttached();
  await page.keyboard.press("Escape");
  // 资料库：空的规则包里没有条目，可以新建
  await page.locator(".wb-node", { hasText: "Lore" }).first().click();
  await expect(page.getByText("No entries yet.")).toBeVisible();
  await page.getByRole("button", { name: "New entry" }).click();
  await expect(page.getByText("1 entries, 1 on")).toBeVisible();
  // 公式速查在 IDE 的工具里
  await page.locator(".wb-ide-tooltabs button", { hasText: "Reference" }).click();
  await expect(page.getByText("Roll 4d6 and keep the highest 3")).toBeVisible();
  await shot(page, "admin-rules");
  await page.getByRole("button", { name: "Materials" }).click();
  await expect(page.getByText("demo").first()).toBeVisible();
  // 模型配置：建一套，开局和局的设置里的下拉菜单能选
  await page.getByRole("button", { name: "Model profiles" }).click();
  await page.getByRole("button", { name: "New profile" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Testing");
  await page.getByLabel("Rulings").selectOption("fake");
  await page.getByLabel("Model").first().fill("cheap-judge");
  await page.getByLabel("Everything else").selectOption("fake");
  await page.getByLabel("Model").nth(1).fill("cheap-writer");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.locator("td", { hasText: "fake/cheap-judge + fake/cheap-writer" })).toBeVisible();
  await shot(page, "admin-profiles");
  await page.getByRole("button", { name: "Games" }).click();
  await expect(page.locator("option", { hasText: "Testing（fake/cheap-judge + fake/cheap-writer）" }).first()).toBeAttached();
  // 选中上一个测试建的局，看世界状态和 LLM 调用面板
  await page.getByRole("button", { name: "Games" }).click();
  await page.locator(".sk-chip", { hasText: "e2e" }).first().click();
  // 这一局的经过导出成 PDF（文件名用局名）
  const story = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export the story (PDF)" }).click();
  const pdf = await story;
  expect(pdf.suggestedFilename()).toMatch(/^e2e.*\.pdf$/);
  expect(readFileSync(await pdf.path()).subarray(0, 4).toString()).toBe("%PDF");
  await page.getByRole("button", { name: "World state" }).click();
  await expect(page.locator("pre.sk-code").first()).toContainText("game_seconds");
  await page.getByRole("button", { name: "LLM calls" }).click();
  // 先是按用途的汇总（次数、输入、命中缓存、输出、花费），下面是每次调用；点一次调用看 prompt
  await expect(page.getByText("adjudicate").first()).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText("Cached", { exact: true })).toBeVisible();
  await page.locator("td", { hasText: /^#\d+$/ }).first().click();
  await expect(page.getByText("System prompt")).toBeVisible();
  await shot(page, "admin-llm");
  // 存档：把进行中的 e2e 局存一份；新建一局时从这个存档开始（座位全新，给加入链接）；
  // 再把存档加载到新局本身（按名字对应座位），原来的进度先自动存一份
  {
    await page.getByRole("button", { name: "Games" }).click();
    await page.locator(".sk-chip", { hasText: "e2e" }).first().click();
    const savesCard = page.locator(".sk-card", { has: page.getByRole("heading", { name: "Saves", exact: true }) });
    await savesCard.getByPlaceholder("Save name").fill("night one");
    await savesCard.getByRole("button", { name: "Save", exact: true }).click();
    await expect(savesCard.locator(".sk-saves li", { hasText: "night one" })).toBeVisible();
    if (SHOTS) await savesCard.screenshot({ path: `${SHOTS}/admin-saves.png` });
    const games = (await (await page.request.get(`${SERVER}/api/admin/games`)).json()) as { name: string; rulepack_id: string; rulepack_version: number }[];
    const src = games.find((g) => g.name === "e2e")!;
    const form = page.locator(".sk-card", { has: page.getByRole("heading", { name: "New game" }) });
    await form.getByLabel("Name").fill("replay");
    await form.getByLabel("Rule pack version").selectOption(`${src.rulepack_id}@${src.rulepack_version}`);
    await form.getByLabel("Scenario").selectOption("demo");
    const pick = form.getByLabel("Start from a save (optional)");
    await pick.selectOption((await pick.locator("option", { hasText: "night one" }).getAttribute("value")) ?? "");
    await expect(form.getByText("Uses the save's rule version and map")).toBeVisible();
    await form.getByRole("button", { name: "Create" }).click();
    await expect(form.locator(".sk-invite")).toHaveCount(3, { timeout: 10_000 }); // 三个新座位的加入链接
    if (SHOTS) await form.screenshot({ path: `${SHOTS}/admin-new-from-save.png` });
    // 新局被选中：已经是进行中（和存档时同一轮），存档列表里有 night one
    await expect(page.locator(".sk-chip.active", { hasText: "replay" })).toBeVisible();
    await expect(page.getByText(/Running · Round \d+/).first()).toBeVisible({ timeout: 10_000 });
    const card = page.locator(".sk-card", { has: page.getByRole("heading", { name: "Saves", exact: true }) });
    const row = card.locator(".sk-saves li", { hasText: "night one" });
    await row.getByRole("button", { name: "Load into this game" }).click();
    // 对应表：默认同名的玩家接手
    const seats = row.locator(".sk-saves-seats select");
    await expect(seats).toHaveCount(3);
    for (let i = 0; i < 3; i++) expect(await seats.nth(i).locator("option:checked").textContent()).toMatch(/^Player\d$/);
    if (SHOTS) await card.screenshot({ path: `${SHOTS}/admin-load-seats.png` });
    await row.getByRole("button", { name: "Load it" }).click();
    await expect(card.locator(".sk-saves li", { hasText: "Auto-saved before loading “night one”" })).toBeVisible({ timeout: 10_000 });
    await expect(card.locator(".sk-invite")).toHaveCount(0); // 都由原来的座位接手，没有新链接
    if (SHOTS) await card.screenshot({ path: `${SHOTS}/admin-loaded.png` });
  }
  // 重新开始整局（点两下），回到开局之前、可以再开始；结束以后可以删除本局（也点两下）
  await page.getByRole("button", { name: "Games" }).click();
  await page.locator(".sk-chip", { hasText: "e2e" }).first().click();
  await page.getByRole("button", { name: "Restart the whole game" }).click();
  await page.getByRole("button", { name: "Yes, restart" }).click();
  await expect(page.getByRole("button", { name: "Start the game (keeper opening)" })).toBeVisible({ timeout: 10_000 });
  await shot(page, "admin-restarted");
  await page.getByRole("button", { name: "End the game" }).click();
  await page.getByRole("button", { name: "Delete this game" }).click();
  await page.getByRole("button", { name: "Yes, delete" }).click();
  await expect(page.locator(".sk-chip", { hasText: "e2e" })).toHaveCount(0, { timeout: 10_000 });
});
