// form-history.js — the way back to a form with unsaved edits when the operator declines to leave it. app.js numbers
// each entry of the window's history in its state ({seq}).

// Return from the entry shown to the form's, number `formSeq`. A new entry (a link, a typed hash) follows the form's: it
// gets the number after it and stays, for a Forward.
export function returnToForm(history, formSeq) {
  if (typeof history.state?.seq !== 'number') history.replaceState({ ...history.state, seq: formSeq + 1 }, '');
  history.go(formSeq - history.state.seq);
}
