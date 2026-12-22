import Fixture

namespace PolicyBoundary

-- The sole model change in this test is ≤ becoming <.
theorem atMinimum : ¬ spend 10 := by
  intro h
  have bad := h.2.2.2.2.2.1
  simp [policy, branch] at bad

end PolicyBoundary
