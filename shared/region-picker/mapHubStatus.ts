export type MapConfigStatus = boolean | undefined;

export function isMapSetupUnavailable(
  clientKey: string,
  configured: MapConfigStatus,
  isError: boolean,
): boolean {
  return !clientKey.trim() && (isError || configured === false);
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
