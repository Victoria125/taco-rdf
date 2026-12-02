/-!
# The kind of a connection, and what the NICE-Food export keeps of it

A *model* of two pieces of TACO-RDF:

- `taco_rdf.graph.cdno_measurement_types`: a nutrient's link to a CDNO class types its values with that class
  in the export when the link is exact or close, and not when it is broader, narrower or related;
- `scripts/connection_types.py:NEVO_RULE`: the kind a shared code's verdict gives the link to NEVO's code.

`verification/connection_types_check.py` checks that these constructors are the code's, and copies the model
(between the two `model` markers) into a generated certificate that checks the data. This file proves what
follows from the model alone: the export cannot tell an exact link from a close one, nor a related link from
no link, so the kind has to be written somewhere else to be read. It does not prove that any link is right.

No Mathlib, no admitted proofs.
-/

namespace ConnectionTypes

-- model:begin
inductive Kind where
  | exact | close | broad | narrow | related
  deriving DecidableEq, Repr

/-- Whether a nutrient's link of this kind to a CDNO class types the nutrient's values with it. -/
def typesValues : Kind → Bool
  | .exact => true
  | .close => true
  | .broad => false
  | .narrow => false
  | .related => false

/-- A nutrient's link to a CDNO class, if it has one; the export sees only whether values are typed. -/
def typed : Option Kind → Bool
  | some k => typesValues k
  | none => false

inductive Verdict where
  | sameChecked | sameByDefinition | sameOtherUnit | otherCode | calculatedOtherWay | toConfirm
  deriving DecidableEq, Repr

/-- The kind of the link from a TACO nutrient to the NEVO code it shares, from the code's verdict. -/
def nevoKind : Verdict → Kind
  | .sameChecked => .exact
  | .sameByDefinition => .exact
  | .sameOtherUnit => .exact
  | .otherCode => .exact
  | .calculatedOtherWay => .close
  | .toConfirm => .close

/-- The verdicts that say the two codes are the same quantity. -/
def sameQuantity : Verdict → Bool
  | .sameChecked | .sameByDefinition | .sameOtherUnit | .otherCode => true
  | .calculatedOtherWay | .toConfirm => false
-- model:end

/-- An exact link and a close one give the same export. -/
theorem exact_and_close_look_the_same : typesValues .exact = typesValues .close := rfl

/-- So do a related link and no link at all. -/
theorem related_and_none_look_the_same : typed (some .related) = typed none := rfl

theorem typesValues_not_injective : ¬ Function.Injective typesValues := by
  intro h
  exact absurd (h exact_and_close_look_the_same) (by decide)

/-- No reading of the export gives back the kind of a link. -/
theorem kind_not_recoverable_from_export :
    ¬ ∃ back : Bool → Kind, ∀ k : Kind, back (typesValues k) = k := by
  intro h
  obtain ⟨back, inverse⟩ := h
  have e := inverse Kind.exact
  have c := inverse Kind.close
  rw [exact_and_close_look_the_same] at e
  exact absurd (e.symm.trans c) (by decide)

/-- Nor whether a nutrient has a related link or none. -/
theorem link_not_recoverable_from_export :
    ¬ ∃ back : Bool → Option Kind, ∀ k : Option Kind, back (typed k) = k := by
  intro h
  obtain ⟨back, inverse⟩ := h
  have r := inverse (some Kind.related)
  have n := inverse none
  rw [related_and_none_look_the_same] at r
  exact absurd (r.symm.trans n) (by decide)

/-- Under the rule, a link to NEVO's code is exact exactly when the verdict says it is the same quantity. -/
theorem exact_iff_same_quantity : ∀ v : Verdict, nevoKind v = .exact ↔ sameQuantity v = true := by
  intro v
  cases v <;> decide

/-- And no shared code is merely related: each is at least close, as reusing NEVO's code presumes. -/
theorem every_shared_code_types : ∀ v : Verdict, typesValues (nevoKind v) = true := by
  intro v
  cases v <;> rfl

end ConnectionTypes
