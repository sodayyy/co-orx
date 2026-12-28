import Mathlib.Tactic.Linarith
import BoxpackParametric

/-!
  Palomar Challenge File (Immutable Spec):
  Core Harness Rule-Adaptation & Bound-Transfer Claims for `or_continuous_loop.py`.
-/
namespace CoOrx.SideTheoremsChallenge

open Boxpack.Parametric

def Claim_transferLB : Prop :=
  ∀ {L : Type} {old new : L → Prop} {f g : L → Rat} {b : Rat},
    (∀ x, new x → old x) →
    (∀ x, new x → f x ≤ g x) →
    (∀ x, old x → b ≤ f x) →
    ∀ x, new x → b ≤ g x

def Claim_homogeneous_linear_fee_preserves_min : Prop :=
  ∀ {L : Type} {F : L → Prop} {N : L → Rat} {b c M : Rat} {x : L},
    0 ≤ b →
    IsMinOn F N x →
    IsMinOn F (fun y => b * N y + c * M) x

def Claim_heterogeneous_fee_lb_sound : Prop :=
  ∀ {N C M W_max b_min c_min : Rat},
    0 < W_max →
    0 ≤ b_min →
    M ≤ N * W_max →
    b_min * N + c_min * M ≤ C →
    M / W_max ≤ N ∧ b_min * (M / W_max) + c_min * M ≤ C

def Claim_chain_pressure_relax_and_refute : Prop :=
  ∀ {Q A p_old p_new : Rat},
    0 < A →
    Q / A ≤ p_old →
    p_old ≤ p_new →
    Q / A ≤ p_new

def Claim_truck_count_pruning_sound : Prop :=
  ∀ {k : Nat} {N M W_max : Rat},
    0 < W_max →
    M ≤ N * W_max →
    (k : Rat) * W_max < M →
    (k : Rat) < N

end CoOrx.SideTheoremsChallenge
