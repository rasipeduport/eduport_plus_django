// The exam sheets' date / time controls exactly as they render them -- without futureOnly -- holding their own slot.
import { useState } from 'react';
import { SlotEditor } from '@/components/exams/slot-editor';

export function SlotEditorHost({ initial }) {
  const [slot, setSlot] = useState(initial);
  return <SlotEditor slot={slot} onChange={setSlot} />;
}
