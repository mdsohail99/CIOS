import type { SectionId } from './constants';

export type ConfirmRequest = { title: string; body: string; confirmLabel: string; onConfirm: () => void };
export type SetConfirm = (request: ConfirmRequest | null) => void;
export type SetMsg = (message: string) => void;
export type SetSavedSection = (section: SectionId | null) => void;
