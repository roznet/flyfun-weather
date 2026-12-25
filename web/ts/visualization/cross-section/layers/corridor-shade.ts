/** Graded corridor icing (#1137): the opacity factor of a (possibly matched)
 *  zone, built on the server. 1 when the zone carries none (route view, Max). */
export function corridorZoneShade(
  z: { corridorShade?: number },
  matched: { corridorShade?: number } | null,
): number {
  const a = z.corridorShade;
  const b = matched?.corridorShade;
  if (a == null && b == null) return 1;
  if (a != null && b != null) return Math.max(a, b);
  return (a ?? b) as number;
}
