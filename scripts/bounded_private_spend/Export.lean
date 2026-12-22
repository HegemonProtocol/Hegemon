import Lean.CoreM
import Lean.Util.ForEachExpr
import Lean.Util.CollectAxioms
import Lean.Data.Json

open Lean

private def model := `Hegemon.Policy.BoundedPrivateSpend

-- Bound variables use de Bruijn indices. Retain every kernel expression node
-- except metadata and local binder names. No pretty-printer settings are used.
private def universeTree : Level → Json
  | .zero => "zero"
  | .succ u => Json.arr #["succ", universeTree u]
  | .max u v => Json.arr #["max", universeTree u, universeTree v]
  | .imax u v => Json.arr #["imax", universeTree u, universeTree v]
  | .param n => Json.arr #["param", toJson n]
  | .mvar _ => panic! "unexpected universe metavariable"

private def tree : Expr → Json
  | .bvar i => Json.arr #["bound", toJson i]
  | .sort u => Json.arr #["sort", universeTree u]
  | .const n us => Json.arr #["const", toJson n, toJson (us.map universeTree)]
  | .app f a => Json.arr #["app", tree f, tree a]
  | .lam _ t b bi => Json.arr #["lambda", reprStr bi, tree t, tree b]
  | .forallE _ t b bi => Json.arr #["forall", reprStr bi, tree t, tree b]
  | .letE _ t v b nd => Json.arr #["let", tree t, tree v, tree b, toJson nd]
  | .lit (.natVal n) => Json.arr #["nat", toJson n]
  | .lit (.strVal s) => Json.arr #["string", s]
  | .proj n i b => Json.arr #["proj", toJson n, toJson i, tree b]
  | .mdata _ b => tree b
  | .fvar _ | .mvar _ => panic! "unexpected free variable or metavariable"

private def references (e : Expr) : IO (Array Name) := do
  if e.hasMVar || e.hasFVar then throw <| IO.userError "expected closed kernel expression"
  let refs ← IO.mkRef #[]
  e.forEach fun
    | .const n _ | .proj n _ _ => refs.modify (·.push n)
    | _ => pure ()
  refs.get

private def describe (c : ConstantInfo) : IO (Json × Array Name) := do
  if c.isUnsafe || c.isPartial then throw <| IO.userError s!"unsafe or partial: {c.name}"
  let mut deps ← references c.type
  let data ← match c with
    | .thmInfo _ => pure <| Json.arr #["theorem"] -- Never follow theorem proof bodies.
    | .defnInfo d =>
      deps := deps ++ (← references d.value)
      pure <| Json.arr #["definition", tree d.value]
    | .inductInfo i =>
      -- A structure's type alone says nothing about its fields and their predicates.
      deps := deps ++ i.ctors.toArray ++ i.all.toArray
      pure <| Json.arr #["inductive", toJson i.numParams, toJson i.numIndices,
        toJson i.all, toJson i.ctors]
    | .ctorInfo v =>
      deps := deps.push v.induct
      pure <| Json.arr #["constructor", toJson v.induct, toJson v.cidx,
        toJson v.numParams, toJson v.numFields]
    | _ => throw <| IO.userError s!"opaque, axiom or unsupported declaration: {c.name}"
  return (Json.arr #[toJson c.levelParams, tree c.type, data], deps)

private def checkClaim (env : Environment) (n : Name) : IO Unit := do
  let some (.thmInfo _) := env.find? n
    | throw <| IO.userError s!"expected theorem: {n}"
  let query : Lean.CoreM (Array Name) := Lean.collectAxioms n
  let axioms ← query.toIO' {fileName := "policy-lock", fileMap := default} {env}
  for a in axioms do
    unless [`propext, `Classical.choice, `Quot.sound].contains a do
      throw <| IO.userError s!"unexpected axiom {a} under {n}"

unsafe def main (args : List String) : IO Unit := do
  initSearchPath (← findSysroot)
  let witness :: claims := args | throw <| IO.userError "expected witness and claims"
  let env ← importModules (loadExts := false) (level := OLeanLevel.private)
    #[{module := model}, {module := witness.toName}] {} 0
  for n in [`PolicyBoundary.canonical, `PolicyBoundary.early, `PolicyBoundary.later,
      `PolicyBoundary.atMinimum] do checkClaim env n
  let mut pending := claims.map String.toName
  let mut seen : NameSet := {}
  let mut records := #[]
  for n in pending do checkClaim env n
  while let n :: rest := pending do
    pending := rest
    if seen.contains n then continue
    seen := seen.insert n
    let some idx := env.getModuleIdxFor? n
      | throw <| IO.userError s!"unresolved constant {n}"
    let owner := env.header.moduleNames[idx.toNat]!
    if owner != model then
      if claims.contains n.toString || (`Hegemon).isPrefixOf owner then
        throw <| IO.userError s!"unexpected project dependency {n} from {owner}"
      continue
    let some c := env.find? n | throw <| IO.userError s!"missing declaration {n}"
    let (record, deps) ← describe c
    records := records.push (n.toString, record)
    pending := deps.toList ++ pending
  IO.println (Json.mkObj records.toList).compress
