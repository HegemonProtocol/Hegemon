import Hegemon.Policy.BoundedPrivateSpend

open Hegemon.Policy.BoundedPrivateSpend

namespace PolicyBoundary

-- A fully populated canonical policy. No hash or release is required.
def branch : Branch := ⟨true, fun _ => 1, 10, false, zeroHash, false⟩
def policy : Policy := ⟨fun _ => branch, fun _ => 1⟩
def spend (height : Nat) : Prop :=
  Accepted True (fun _ => zeroHash) policy false height ⟨branch.authority, zeroSecret⟩
    ⟨false, zeroSecret⟩

theorem canonical : PolicyCanonical policy := by
  refine ⟨rfl, fun _ => ?_, by decide, fun _ => (by decide : 1 < modulus)⟩
  change BranchCanonical branch
  refine ⟨by decide, fun _ => (by decide : 1 < modulus),
    fun _ => by simp [branch, zeroHash], ?_, ?_, ?_⟩
  · intro _ h
    have bad := congrFun h 0
    exact Nat.one_ne_zero bad
  · intro h
    contradiction
  · exact fun _ => ⟨rfl, rfl⟩

theorem early : ¬ spend 9 := by
  intro h
  have bad := h.2.2.2.2.2.1
  simp [policy, branch] at bad

theorem later : spend 11 := by
  refine ⟨canonical, by decide, trivial, rfl, rfl, by decide, ?_, rfl, ?_, fun _ => rfl⟩
  · exact fun _ => rfl
  · exact fun _ => rfl

end PolicyBoundary
