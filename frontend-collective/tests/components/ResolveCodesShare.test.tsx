// COL2-004 fix1: 주거 resolve-codes 요청 공유는 "진행 중인 요청"만. 응답을 받은 뒤에는 들고 있지 않는다.
// 실제 mapClient 를 쓰고, axios 전송(adapter)만 시험용으로 바꾼다. 시계는 node:test 가상 시계.
import { test, mock } from "node:test";
import assert from "node:assert/strict";
import axios, { type AxiosAdapter, type InternalAxiosRequestConfig } from "axios";

type Pending = { url: string; resolve: (code: string) => void; reject: (e: Error) => void };
const sent: Pending[] = [];

const fakeAdapter: AxiosAdapter = (config: InternalAxiosRequestConfig) =>
  new Promise((resolve, reject) => {
    const url = `${config.baseURL ?? ""}${config.url ?? ""}`;
    sent.push({
      url,
      resolve: (code) =>
        resolve({
          data: { level: "sigungu", selected_codes: [code], labels: [code], has_selection: true },
          status: 200,
          statusText: "OK",
          headers: {},
          config,
        }),
      reject,
    });
  });

// mapClient 의 axios 인스턴스는 모듈을 읽을 때 만들어지므로, 기본 전송을 먼저 바꾼 뒤 불러온다.
axios.defaults.adapter = fakeAdapter;
const load = () => import("../../src/api/mapClient");

const flush = async () => {
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
};
const waitSent = async (n: number) => {
  for (let i = 0; i < 50 && sent.length < n; i += 1) await new Promise<void>((r) => setImmediate(r));
  assert.equal(sent.length, n);
};

const A = { assetType: "apartment", addr1: "경기도", addr2: "화성시", gu: [], leaf: ["정남면"] };
const B = { assetType: "apartment", addr1: "충청북도", addr2: "청주시", gu: ["흥덕구"], leaf: ["복대동"] };

test("진행 중 같은 URL 3개 → 네트워크 1개, 같은 응답", async () => {
  sent.length = 0;
  const { fetchCollectiveMapResolveCodes: f } = await load();
  const calls = [f(A), f(A), f(A)];
  await waitSent(1);
  sent[0].resolve("41593");
  const rs = await Promise.all(calls);
  assert.equal(sent.length, 1);
  for (const r of rs) assert.deepEqual(r.selected_codes, ["41593"]);
});

test("응답을 받은 직후 같은 URL 을 다시 부르면 네트워크로 나간다(가상 시계, 0초·1초·29초)", async () => {
  sent.length = 0;
  mock.timers.enable({ apis: ["Date"], now: 599_500 });
  try {
    const { fetchCollectiveMapResolveCodes: f } = await load();
    // 서버 캐시 만료 0.5초 전에 옛 코드를 받는다
    const first = f(A);
    await waitSent(1);
    sent[0].resolve("41590");
    assert.deepEqual((await first).selected_codes, ["41590"]);

    // 같은 시각(0초 뒤) — 보관하지 않으므로 바로 다시 나간다
    const again0 = f(A);
    await waitSent(2);
    sent[1].resolve("41590");
    await again0;

    // 서버 캐시 만료 뒤(t=601초) — 새 요청이 나가고 갱신 코드를 받는다
    mock.timers.tick(1_500);
    const again1 = f(A);
    await waitSent(3);
    sent[2].resolve("41593");
    assert.deepEqual((await again1).selected_codes, ["41593"]);

    // 이전 구현의 30초 보관 구간 안(t=629초)에도 네트워크로 나간다
    mock.timers.tick(28_000);
    const again2 = f(A);
    await waitSent(4);
    sent[3].resolve("41593");
    assert.deepEqual((await again2).selected_codes, ["41593"]);
  } finally {
    mock.timers.reset();
  }
});

test("실패하면 진행 중 호출자 모두 같은 오류, 다음 호출은 새 네트워크", async () => {
  sent.length = 0;
  const { fetchCollectiveMapResolveCodes: f } = await load();
  const c1 = f(A);
  const c2 = f(A);
  await waitSent(1);
  const boom = new Error("boom");
  sent[0].reject(boom);
  const [r1, r2] = await Promise.allSettled([c1, c2]);
  assert.equal(r1.status, "rejected");
  assert.equal(r2.status, "rejected");
  assert.equal((r1 as PromiseRejectedResult).reason, (r2 as PromiseRejectedResult).reason);
  const next = f(A);
  await waitSent(2);
  sent[1].resolve("41593");
  await next;
});

test("다른 지역 URL 은 따로, 진행 중 A·B 가 섞이지 않는다", async () => {
  sent.length = 0;
  const { fetchCollectiveMapResolveCodes: f } = await load();
  const a = f(A);
  const b = f(B);
  await waitSent(2);
  assert.notEqual(sent[0].url, sent[1].url);
  sent[1].resolve("43113");
  sent[0].resolve("41593");
  assert.deepEqual((await a).selected_codes, ["41593"]);
  assert.deepEqual((await b).selected_codes, ["43113"]);
});

test("비주거 URL 은 공유하지 않는다(동시 2개 → 네트워크 2개)", async () => {
  sent.length = 0;
  const { fetchCollectiveMapResolveCodes: f } = await load();
  const c1 = f({ ...A, assetType: "collective_shop", commercial: true });
  const c2 = f({ ...A, assetType: "collective_shop", commercial: true });
  await waitSent(2);
  assert.ok(sent[0].url.startsWith("/api/collective/commercial/"));
  sent[0].resolve("1");
  sent[1].resolve("1");
  await Promise.all([c1, c2]);
  await flush();
});
