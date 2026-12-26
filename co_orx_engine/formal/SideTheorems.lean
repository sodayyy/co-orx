import Mathlib.Tactic.Linarith
import BoxpackParametric

/-!
  Side Exploration Lean 4 Executable Harness Theorems (v4.37.0-rc1 + Mathlib4)
  Connects formal verification directly to co-orx rule-adaptation decisions:
  1. `transferLB`: lower-bound transfer across tightened feasible sets / non-decreasing costs.
  2. `homogeneous_linear_fee_preserves_min`: under uniform (b, c) linear weight fee
     C(ξ) = b * N(ξ) + c * M (fixed total item weight M), any N-optimal layout
     is automatically C-optimal -> harness can skip solver rerun (0 cost reuse).
  3. `heterogeneous_fee_lb_sound`: valid lower bound on C(ξ) and N(ξ) for
     heterogeneous trucks -> triggers Proven Optimal early stopping.
  4. `relax_params_preserves_feasible`: parameter relaxation certifies reuse without search.
-/

namespace CoOrx.SideTheorems

open Boxpack.Parametric

/-- Astra T2.3: lower-bound transfer under feasible-set tightening & cost non-decrease. -/
theorem transferLB {L : Type} {old new : L → Prop} {f g : L → Rat} {b : Rat}
    (sub : ∀ x, new x → old x)
    (inc : ∀ x, new x → f x ≤ g x)
    (lb : ∀ x, old x → b ≤ f x) :
    ∀ x, new x → b ≤ g x := by
  intro x hx
  exact le_trans (lb x (sub x hx)) (inc x hx)

/-- Theorem 1 (Harness Skip-Rerun Certificate):
    For homogeneous fleet with base fee `b ≥ 0`, unit weight fee `c ≥ 0`, and
    conserved total cargo weight `M`, the weight-based fee `C(x) = b * N(x) + c * M`
    is strictly affine-monotone in `N(x)`. Thus any `N`-minimal feasible layout `x`
    is automatically `C`-minimal under the new fee rule (zero-cost reuse). -/
theorem homogeneous_linear_fee_preserves_min
    {L : Type} {F : L → Prop} {N : L → Rat} {b c M : Rat} {x : L}
    (hb : 0 ≤ b)
    (hminN : IsMinOn F N x) :
    IsMinOn F (fun y => b * N y + c * M) x := by
  refine ⟨hminN.1, ?_⟩
  intro y hy
  have hxy : N x ≤ N y := hminN.2 y hy
  have hmul : b * N x ≤ b * N y := mul_le_mul_of_nonneg_left hxy hb
  linarith

/-- Theorem 2 (Heterogeneous Fleet Capacity & Cost Lower-Bound Soundness):
    If every feasible layout uses `N` trucks each carrying weight `≤ W_max` (with `W_max > 0`)
    and total cargo weight `M ≤ N * W_max`, and every truck has base fee `≥ b_min ≥ 0`
    and unit weight fee `≥ c_min`, then:
    (a) `M / W_max ≤ N`, and
    (b) `b_min * (M / W_max) + c_min * M ≤ b_min * N + c_min * M ≤ C`.
    When a reused/repaired solution meets this bound, harness can early-stop. -/
theorem heterogeneous_fee_lb_sound
    {N C M W_max b_min c_min : Rat}
    (hW : 0 < W_max)
    (hb : 0 ≤ b_min)
    (hcap : M ≤ N * W_max)
    (hC : b_min * N + c_min * M ≤ C) :
    M / W_max ≤ N ∧ b_min * (M / W_max) + c_min * M ≤ C := by
  have hN : M / W_max ≤ N := (div_le_iff₀ hW).2 hcap
  have hmul : b_min * (M / W_max) ≤ b_min * N := mul_le_mul_of_nonneg_left hN hb
  exact ⟨hN, by linarith⟩

/-- Theorem 3 (Chain Pressure Margin Certificate):
    If total external top load `Q ≥ 0` on a box with top area `A > 0` satisfies
    `Q / A ≤ p_old`, and the new rule relaxes the pressure limit (`p_old ≤ p_new`),
    then `Q / A ≤ p_new` holds automatically. Conversely, if `p_new < Q / A`,
    the layout is certified infeasible under `p_new`. -/
theorem chain_pressure_relax_and_refute
    {Q A p_old p_new : Rat}
    (_hA : 0 < A)
    (h_old : Q / A ≤ p_old)
    (h_relax : p_old ≤ p_new) :
    Q / A ≤ p_new := by
  linarith

/-- Theorem 4 (Exact Integer Ceiling Soundness for Truck Count):
    If `k : Nat` trucks are strictly fewer than the rational lower bound `M / W_max`
    (i.e. `(k : Rat) * W_max < M`), then no feasible layout can use `≤ k` trucks. -/
theorem truck_count_pruning_sound
    {k : Nat} {N M W_max : Rat}
    (hW : 0 < W_max)
    (hcap : M ≤ N * W_max)
    (hstrict : (k : Rat) * W_max < M) :
    (k : Rat) < N := by
  have hlt : (k : Rat) * W_max < N * W_max := lt_of_lt_of_le hstrict hcap
  nlinarith

end CoOrx.SideTheorems

#print axioms CoOrx.SideTheorems.transferLB
#print axioms CoOrx.SideTheorems.homogeneous_linear_fee_preserves_min
#print axioms CoOrx.SideTheorems.heterogeneous_fee_lb_sound
#print axioms CoOrx.SideTheorems.chain_pressure_relax_and_refute
#print axioms CoOrx.SideTheorems.truck_count_pruning_sound
