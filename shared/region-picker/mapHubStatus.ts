export type MapConfigStatus = boolean | undefined;

export function isMapSetupUnavailable(
  clientKey: string,
  configured: MapConfigStatus,
): boolean {
  return !clientKey.trim() && configured === false;
}

export function shouldShowNeighborStatus(input: {
  hasSelection: boolean;
  upperOnly: boolean;
  neighborGraphReady: boolean;
  candidateCount: number;
  withinSelectionLimit: boolean;
}): boolean {
  return (
    input.hasSelection &&
    !input.upperOnly &&
    input.neighborGraphReady &&
    input.candidateCount > 0 &&
    input.withinSelectionLimit
  );
}
