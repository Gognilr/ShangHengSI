import type { InjectionKey, Ref } from 'vue'

// Ephemeral opt-in from a checked bid project; never write the global sidebar preference.
export const bidDeskShell: InjectionKey<{ hidden: Ref<boolean> }> = Symbol('bidDeskShell')
