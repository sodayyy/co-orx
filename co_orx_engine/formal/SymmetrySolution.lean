import Mathlib.Tactic.Linarith
import SymmetryChallenge

namespace CoOrx.SymmetrySolution

open CoOrx.SymmetryChallenge

theorem proof_ReflBounds : Claim_ReflBounds := by
  intro L x l hx hle
  unfold reflX
  constructor <;> linarith

theorem proof_ReflDisjoint : Claim_ReflDisjoint := by
  intro L x1 l1 x2 l2 hsep
  unfold reflX
  linarith

theorem proof_ReflOverlapLen : Claim_ReflOverlapLen := by
  intro L x1 l1 x2 l2
  unfold overlapLen reflX
  rcases le_total x1 x2 with hx | hx <;>
  rcases le_total (x1 + l1) (x2 + l2) with h2 | h2
  · rw [min_eq_left h2, max_eq_right hx]
    have ha : L - x2 ≤ L - x1 := by linarith
    have hb : L - (x2 + l2) ≤ L - (x1 + l1) := by linarith
    have hc : L - (x1 + l1) + l1 = L - x1 := by linarith
    have hd : L - (x2 + l2) + l2 = L - x2 := by linarith
    rw [hc, hd, min_eq_right ha, max_eq_left hb]; linarith
  · rw [min_eq_right h2, max_eq_right hx]
    have ha : L - x2 ≤ L - x1 := by linarith
    have hb : L - (x1 + l1) ≤ L - (x2 + l2) := by linarith
    have hc : L - (x1 + l1) + l1 = L - x1 := by linarith
    have hd : L - (x2 + l2) + l2 = L - x2 := by linarith
    rw [hc, hd, min_eq_right ha, max_eq_right hb]; linarith
  · rw [min_eq_left h2, max_eq_left hx]
    have ha : L - x1 ≤ L - x2 := by linarith
    have hb : L - (x2 + l2) ≤ L - (x1 + l1) := by linarith
    have hc : L - (x1 + l1) + l1 = L - x1 := by linarith
    have hd : L - (x2 + l2) + l2 = L - x2 := by linarith
    rw [hc, hd, min_eq_left ha, max_eq_left hb]; linarith
  · rw [min_eq_right h2, max_eq_left hx]
    have ha : L - x1 ≤ L - x2 := by linarith
    have hb : L - (x1 + l1) ≤ L - (x2 + l2) := by linarith
    have hc : L - (x1 + l1) + l1 = L - x1 := by linarith
    have hd : L - (x2 + l2) + l2 = L - x2 := by linarith
    rw [hc, hd, min_eq_left ha, max_eq_right hb]; linarith

theorem proof_ReflOrientedCoG : Claim_ReflOrientedCoG := by
  intro L xu lu xo lo h1 h2
  unfold reflX
  constructor <;> linarith

theorem proof_BandTranslateInvariant : Claim_BandTranslateInvariant := by
  intro dx x1 l1 x2 l2
  unfold overlapLen
  constructor
  · rcases le_total x1 x2 with hx | hx <;>
    rcases le_total (x1 + l1) (x2 + l2) with h2 | h2
    · have ha : x1 + dx + l1 ≤ x2 + dx + l2 := by linarith
      have hb : x1 + dx ≤ x2 + dx := by linarith
      rw [min_eq_left h2, max_eq_right hx, min_eq_left ha, max_eq_right hb]; linarith
    · have ha : x2 + dx + l2 ≤ x1 + dx + l1 := by linarith
      have hb : x1 + dx ≤ x2 + dx := by linarith
      rw [min_eq_right h2, max_eq_right hx, min_eq_right ha, max_eq_right hb]; linarith
    · have ha : x1 + dx + l1 ≤ x2 + dx + l2 := by linarith
      have hb : x2 + dx ≤ x1 + dx := by linarith
      rw [min_eq_left h2, max_eq_left hx, min_eq_left ha, max_eq_left hb]; linarith
    · have ha : x2 + dx + l2 ≤ x1 + dx + l1 := by linarith
      have hb : x2 + dx ≤ x1 + dx := by linarith
      rw [min_eq_right h2, max_eq_left hx, min_eq_right ha, max_eq_left hb]; linarith
  · rintro ⟨h1, h2⟩
    constructor <;> linarith

end CoOrx.SymmetrySolution
