/** Server-computed model agreement for the cross-section compare view (#1043).
 *
 * Mirrors `GET /flights/{id}/packs/{ts}/compare-agreement`
 * (`weatherbrief.analysis.compare_agreement`). Clients only paint this: tiers,
 * majority severity, worst value, tolerance and the worst-case outline are all
 * decided on the server so every client draws the same picture.
 */

export type AgreementTier = 'all' | 'most' | 'some';

/** Severity carried by an interval: a risk label for icing / CAT / convection,
 *  a cover % for clouds, `'present'` for inversions. */
export type AgreementValue = string | number;

export interface AgreementInterval {
  base_ft: number;
  top_ft: number;
  /** Models with data at this point (the tier's denominator). */
  with_data: number;
  /** Models that have the layer here (within the tolerance for turbulence). */
  agree: number;
  tier: AgreementTier;
  /** The value more than half the models reach (for `some`: the value every
   *  model that has it reaches). This is what the fill colour shows. */
  severity: AgreementValue;
  worst: AgreementValue;
  /** Each model with data: its own value here (`none` / 0 when it has none). */
  by_model: Record<string, AgreementValue>;
  /** Icing only: draw the dashed worst-case outline. */
  worse_outline?: boolean;
}

export interface AgreementBandPoint {
  point_index: number;
  distance_nm: number;
  with_data: number;
  no_data: string[];
  intervals: AgreementInterval[];
  /** Convection only: each model's own risk at the point (top strips). */
  by_model?: Record<string, string>;
  firing?: number;
  /** Convection only: most models fire here (full-height wash). */
  most_fire?: boolean;
  /** Convection only: risk more than half reach (wash colour), `none` otherwise. */
  majority_risk?: string;
}

export interface AgreementLinePoint {
  point_index: number;
  distance_nm: number;
  with_data: number;
  min_ft: number | null;
  max_ft: number | null;
  mean_ft: number | null;
}

export interface CompareAgreement {
  models: string[];
  tolerance_ft: Record<string, number>;
  bands: Record<string, AgreementBandPoint[]>;
  lines: Record<string, AgreementLinePoint[]>;
}
