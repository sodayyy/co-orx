import Mathlib.Tactic.Linarith

/-!
  Palomar Challenge File (Immutable Spec):
  Spatial Symmetry & Column-Band Invariance Theorems for 3D Bin Packing L0-L4.

  When an unpreset logistics rule arrives — e.g. longitudinal axle/CoG balance (rho)
  or multi-stop LIFO unloading order (kappa) — a layout transform (X-reflection or
  disjoint X-band translation/swap) requires ZERO 3D repacking if it preserves all
  L0-L4 physical invariants (bounds, separation, contact overlap length, oriented CoG).
-/
namespace CoOrx.SymmetryChallenge

/-- 1D X-reflection of box `[x, x + l]` inside truck length `L`. -/
def reflX (L x l : Rat) : Rat := L - (x + l)

/-- 1D X-interval overlap length (positive iff intervals overlap). -/
def overlapLen (x1 l1 x2 l2 : Rat) : Rat :=
  min (x1 + l1) (x2 + l2) - max x1 x2

/-- Claim S1: X-reflection preserves truck horizontal bounds `[0, L]`. -/
def Claim_ReflBounds : Prop :=
  ∀ (L x l : Rat), 0 ≤ x → x + l ≤ L →
    0 ≤ reflX L x l ∧ reflX L x l + l ≤ L

/-- Claim S2: X-reflection preserves X-separation (non-overlap along X). -/
def Claim_ReflDisjoint : Prop :=
  ∀ (L x1 l1 x2 l2 : Rat), x1 + l1 ≤ x2 →
    reflX L x2 l2 + l2 ≤ reflX L x1 l1

/-- Claim S3: X-reflection preserves exact 1D X-overlap length
    (hence 2D contact area, support ratio alpha, and chain_area_v1 force shares!). -/
def Claim_ReflOverlapLen : Prop :=
  ∀ (L x1 l1 x2 l2 : Rat),
    overlapLen (reflX L x1 l1) l1 (reflX L x2 l2) l2 = overlapLen x1 l1 x2 l2

/-- Claim S4: X-reflection preserves C8 oriented-box center-of-gravity projection. -/
def Claim_ReflOrientedCoG : Prop :=
  ∀ (L xu lu xo lo : Rat),
    2 * xo ≤ 2 * xu + lu → 2 * xu + lu ≤ 2 * (xo + lo) →
    2 * reflX L xo lo ≤ 2 * reflX L xu lu + lu ∧
    2 * reflX L xu lu + lu ≤ 2 * (reflX L xo lo + lo)

/-- Claim S5: Uniform X-translation of a floor-isolated band by `dx` preserves
    exact overlap length AND oriented CoG projection (enabling zero-repack band swaps!). -/
def Claim_BandTranslateInvariant : Prop :=
  ∀ (dx x1 l1 x2 l2 : Rat),
    overlapLen (x1 + dx) l1 (x2 + dx) l2 = overlapLen x1 l1 x2 l2 ∧
    (2 * x2 ≤ 2 * x1 + l1 ∧ 2 * x1 + l1 ≤ 2 * (x2 + l2) →
      2 * (x2 + dx) ≤ 2 * (x1 + dx) + l1 ∧ 2 * (x1 + dx) + l1 ≤ 2 * ((x2 + dx) + l2))

end CoOrx.SymmetryChallenge
