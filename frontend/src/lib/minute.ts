/** A live minute as one mark: FotMob already sends "13’" or "45+2’", other sources a bare number. */
export function minuteLabel(m: string | number | null | undefined): string {
  if (m === null || m === undefined || m === '') return ''
  return `${String(m).trim().replace(/['’]+$/, '')}'`
}
