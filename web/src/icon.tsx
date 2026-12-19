import { config } from "@fortawesome/fontawesome-svg-core";
import "@fortawesome/fontawesome-svg-core/styles.css";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import {
  faSignal,
  faTags,
  faEye,
  faEyeSlash,
  faCopy,
  faPlus,
  faStop,
  faRotateRight,
  faTrashCan,
  faArrowsRotate,
  faGear,
  faBook,
  faMagnifyingGlass,
  faList,
  faDownload,
  faXmark,
  faMicrophone,
  faLanguage,
  faCaretUp,
  faCaretDown,
  faTriangleExclamation,
  faRightFromBracket,
} from "@fortawesome/free-solid-svg-icons";

config.autoAddCss = false;
const icons = {
  signal: faSignal,
  tags: faTags,
  show: faEye,
  hide: faEyeSlash,
  copy: faCopy,
  plus: faPlus,
  stop: faStop,
  retry: faRotateRight,
  trash: faTrashCan,
  refresh: faArrowsRotate,
  settings: faGear,
  book: faBook,
  search: faMagnifyingGlass,
  list: faList,
  download: faDownload,
  close: faXmark,
  transcribe: faMicrophone,
  translate: faLanguage,
  up: faCaretUp,
  down: faCaretDown,
  warning: faTriangleExclamation,
  logout: faRightFromBracket,
};

export function Icon({ name }: { name: keyof typeof icons }) {
  return (
    <FontAwesomeIcon
      className="app-icon"
      icon={icons[name]}
      aria-hidden="true"
    />
  );
}
