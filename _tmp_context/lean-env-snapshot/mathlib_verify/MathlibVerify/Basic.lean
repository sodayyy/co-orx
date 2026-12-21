import Mathlib.Tactic

theorem co_env_ready (x y : ℕ) (h1 : x + y = 10) (h2 : x ≤ 4) : y ≥ 6 := by
  omega

theorem real_bound_ready (a b : ℝ) (h : a ≤ b) : 2 * a + 1 ≤ 2 * b + 1 := by
  linarith
