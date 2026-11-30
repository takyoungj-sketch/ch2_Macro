/** 답변 근거와 같은 유형 표시. backend `app.ai.dialogue._asset_ko` 와 같은 표다. */
const ASSET_KO: Record<string, string> = {
  commercial: "상업업무",
  factory: "공장창고",
  detached: "단독다가구",
  all: "전체 유형",
};

export function displayAssetType(value: unknown): string | undefined {
  if (typeof value !== "string" || !value.trim()) return undefined;
  return value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => ASSET_KO[part] ?? part)
    .join("·");
}
