import { test } from "node:test";
import assert from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
import AssetKindLegend from "../../src/collective2/AssetKindLegend";
import { ASSET_APPEARANCE, type CollectiveAssetKind } from "../../src/collective2/assetAppearance";
import { periodsDifferNotice } from "../../src/collective2/periodsDifferNotice";
import { guides } from "../../src/components/CollectiveAnalysisGuide";

function legend(kinds: CollectiveAssetKind[]) {
  const html = renderToStaticMarkup(<AssetKindLegend kinds={kinds} />);
  return [...html.matchAll(/<span data-asset-kind="([^"]+)" class="([^"]+)" style="([^"]+)">([^<]+)<\/span>/g)]
    .map(([, kind, className, style, label]) => ({ kind, className, style, label }));
}

test("COL2-006 유형 색: 켠 유형만 받은 순서대로, 색은 ASSET_APPEARANCE 와 같다", () => {
  const kinds: CollectiveAssetKind[] = ["apartment", "officetel", "collective_factory"];
  const items = legend(kinds);
  assert.deepEqual(items.map((item) => item.kind), kinds);
  for (const item of items) {
    const look = ASSET_APPEARANCE[item.kind as CollectiveAssetKind];
    assert.equal(item.label, look.label);
    assert.equal(item.style, `background:#0F172A;color:${look.glow};border-color:${look.glow}`);
    assert.ok(item.className.split(" ").includes("whitespace-nowrap"));
  }
});

test("COL2-006 유형 색: 여섯 유형 모두, 하나도 없으면 비어 있음", () => {
  const all = Object.keys(ASSET_APPEARANCE) as CollectiveAssetKind[];
  assert.deepEqual(legend(all).map((item) => item.kind), all);
  assert.equal(renderToStaticMarkup(<AssetKindLegend kinds={[]} />), "");
});

test("COL2-006 집계기간 문구: 상가만·공장만·둘 다", () => {
  const tail = "의 실제 집계기간이 다릅니다. 각각의 상세에서 기간을 확인하세요.";
  assert.equal(periodsDifferNotice(["collective_shop"]), `주거와 집합상가${tail}`);
  assert.equal(periodsDifferNotice(["collective_factory"]), `주거와 집합공장${tail}`);
  assert.equal(periodsDifferNotice(["collective_shop", "collective_factory"]), `주거와 집합상가·집합공장${tail}`);
});

test("COL2-006 통합 안내: id·storageKey 가 기존 둘과 다르다", () => {
  assert.equal(guides.combined.storageKey, "ch2-macro:hide-collective-combined-analysis-guide");
  assert.equal(new Set(Object.values(guides).map((guide) => guide.storageKey)).size, 3);
  assert.equal(new Set(Object.values(guides).map((guide) => guide.id)).size, 3);
});

test("COL2-006 통합 안내: 여섯 유형 이름이 내용에 다 나온다", () => {
  // 안내 문장은 "연립다세대", 유형 이름은 "연립·다세대" 라서 가운뎃점을 빼고 비교한다.
  const plain = (text: string) => text.replaceAll("·", "");
  const content = plain(JSON.stringify(guides.combined));
  for (const { label } of Object.values(ASSET_APPEARANCE)) assert.ok(content.includes(plain(label)), label);
});
