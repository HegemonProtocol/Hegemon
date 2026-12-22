import Fixture

namespace PolicyBoundary

theorem atMinimum : spend 10 := by
  refine ⟨canonical, by decide, trivial, rfl, rfl, by decide, ?_, rfl, ?_, fun _ => rfl⟩
  · exact fun _ => rfl
  · exact fun _ => rfl

end PolicyBoundary
