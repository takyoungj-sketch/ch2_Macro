import { appearanceFor, type CollectiveAssetKind } from "./assetAppearance";

/** 켜 둔 유형의 이름을 지도 라벨과 같은 색(배경 #0F172A, 글자·테두리 glow)으로 보여 준다. */
export default function AssetKindLegend({ kinds }: { kinds: CollectiveAssetKind[] }) {
  return (
    <>
      {kinds.map((kind) => {
        const look = appearanceFor(kind);
        if (!look) return null;
        return (
          <span
            key={kind}
            data-asset-kind={kind}
            className="mx-0.5 inline-block whitespace-nowrap rounded border px-1"
            style={{ background: "#0F172A", color: look.glow, borderColor: look.glow }}
          >
            {look.label}
          </span>
        );
      })}
    </>
  );
}
