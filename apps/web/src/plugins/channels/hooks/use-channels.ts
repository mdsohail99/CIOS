import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../../../lib/api';
import type { TelegramConfigInput, WhatsAppConfigInput } from '../../../lib/types';
import { useAppStore } from '../../../store/app-store';

export const CHANNELS_STATUS_KEY = ['channels-status'] as const;
export const WHATSAPP_PAIRING_KEY = ['channels-whatsapp-pairing'] as const;

export function useChannelStatus() {
  return useQuery({
    queryKey: CHANNELS_STATUS_KEY,
    queryFn: () => api.getChannelStatus(),
    retry: false,
  });
}

export function useWhatsAppPairing(enabled = true) {
  return useQuery({
    queryKey: WHATSAPP_PAIRING_KEY,
    queryFn: () => api.getWhatsAppPairing(),
    retry: false,
    enabled,
  });
}

export function useUpdateTelegramConfig() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (input: TelegramConfigInput) => api.updateTelegramConfig(input),
    onSuccess: (data) => {
      if (data && 'telegram' in data) {
        qc.setQueryData(CHANNELS_STATUS_KEY, data);
      }
      void qc.invalidateQueries({ queryKey: CHANNELS_STATUS_KEY });
    },
  });
}

export function useDeleteTelegramToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.deleteTelegramToken(),
    onSuccess: (data) => {
      if (data && 'telegram' in data) {
        qc.setQueryData(CHANNELS_STATUS_KEY, data);
      }
      void qc.invalidateQueries({ queryKey: CHANNELS_STATUS_KEY });
    },
  });
}

export function useTestTelegramChannel() {
  return useMutation({
    mutationFn: () => api.testTelegramChannel(),
  });
}

export function useUpdateWhatsAppConfig() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (input: WhatsAppConfigInput) => api.updateWhatsAppConfig(input),
    onSuccess: (data) => {
      if (data && 'whatsapp' in data) {
        qc.setQueryData(CHANNELS_STATUS_KEY, data);
      }
      void qc.invalidateQueries({ queryKey: CHANNELS_STATUS_KEY });
      void qc.invalidateQueries({ queryKey: WHATSAPP_PAIRING_KEY });
    },
  });
}

export function usePairWhatsApp() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.pairWhatsApp(),
    onSuccess: (data) => {
      if (data) {
        qc.setQueryData(WHATSAPP_PAIRING_KEY, data);
      }
      void qc.invalidateQueries({ queryKey: CHANNELS_STATUS_KEY });
      void qc.invalidateQueries({ queryKey: WHATSAPP_PAIRING_KEY });
      void qc.invalidateQueries({ queryKey: ['agent-browser'] });
      if (data?.ok !== false && (data?.adapter === 'playwright' || Boolean(data?.browserRunId))) {
        useAppStore.getState().setAgentOpen(true);
      }
    },
  });
}

export function useDisconnectWhatsApp() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.disconnectWhatsApp(),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: CHANNELS_STATUS_KEY });
      void qc.invalidateQueries({ queryKey: WHATSAPP_PAIRING_KEY });
      void qc.invalidateQueries({ queryKey: ['agent-browser'] });
    },
  });
}
