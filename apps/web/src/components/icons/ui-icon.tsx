import { AddIcon } from '@solar-icons/react/linear/add';
import { AltArrowDownIcon } from '@solar-icons/react/linear/alt-arrow-down';
import { AltArrowLeftIcon } from '@solar-icons/react/linear/alt-arrow-left';
import { AltArrowRightIcon } from '@solar-icons/react/linear/alt-arrow-right';
import { BellIcon } from '@solar-icons/react/linear/bell';
import { ChatRoundDotsIcon } from '@solar-icons/react/linear/chat-round-dots';
import { CheckIcon } from '@solar-icons/react/linear/check';
import { CloseIcon } from '@solar-icons/react/linear/close';
import { DocumentTextIcon } from '@solar-icons/react/linear/document-text';
import { Logout2Icon } from '@solar-icons/react/linear/logout-2';
import { MagnifierIcon } from '@solar-icons/react/linear/magnifier';
import { MenuDotsIcon } from '@solar-icons/react/linear/menu-dots';
import { MoonIcon } from '@solar-icons/react/linear/moon';
import { PanelLeftCloseIcon } from '@solar-icons/react/linear/panel-left-close';
import { PanelLeftOpenIcon } from '@solar-icons/react/linear/panel-left-open';
import { ShieldCheckIcon } from '@solar-icons/react/linear/shield-check';
import { SunIcon } from '@solar-icons/react/linear/sun';
import { UploadMinimalisticIcon } from '@solar-icons/react/linear/upload-minimalistic';

export type UiIconName =
  | 'search'
  | 'sidebar-collapse'
  | 'sidebar-expand'
  | 'chevron-down'
  | 'chevron-right'
  | 'chevron-left'
  | 'bell'
  | 'sun'
  | 'moon'
  | 'close'
  | 'plus'
  | 'check'
  | 'shield-check'
  | 'document'
  | 'chat'
  | 'upload'
  | 'logout'
  | 'more';

const ICON_COMPONENTS = {
  search: MagnifierIcon,
  'sidebar-collapse': PanelLeftCloseIcon,
  'sidebar-expand': PanelLeftOpenIcon,
  'chevron-down': AltArrowDownIcon,
  'chevron-right': AltArrowRightIcon,
  'chevron-left': AltArrowLeftIcon,
  bell: BellIcon,
  sun: SunIcon,
  moon: MoonIcon,
  close: CloseIcon,
  plus: AddIcon,
  check: CheckIcon,
  'shield-check': ShieldCheckIcon,
  document: DocumentTextIcon,
  chat: ChatRoundDotsIcon,
  upload: UploadMinimalisticIcon,
  logout: Logout2Icon,
  more: MenuDotsIcon,
} as const;

export interface UiIconProps {
  name: UiIconName;
  size?: number;
  className?: string;
  dataIcon?: string;
}

export function UiIcon({ name, size = 16, className = '', dataIcon }: UiIconProps) {
  const IconComp = ICON_COMPONENTS[name];
  return (
    <IconComp
      size={size}
      aria-hidden="true"
      data-icon={dataIcon ?? name}
      className={`shrink-0 ${className}`.trim()}
    />
  );
}
