// The architecture section's simulation: spans wait in Kafka while the trace writer is stopped.
export function writerState(up, waiting) {
  const held = !up || waiting > 1
  return {
    held, kafka: held ? `${waiting} waiting` : 'traces topic', writer: up ? 'Kafka consumer' : 'stopped',
    status: `Simulation · ${!up ? 'writer stopped, spans wait in Kafka' : waiting > 1 ? 'writer is back, catching up' : 'writer running'}`,
  }
}
// One 600 ms tick of the plain count (narrow screens and reduced motion, without moving dots).
export const nextWaiting = (up, waiting) => up ? Math.max(0, waiting - 2) : waiting + 1
