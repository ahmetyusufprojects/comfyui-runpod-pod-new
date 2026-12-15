import { useState } from "react";
import { Eye, EyeOff } from "lucide-react";

type Props = Omit<React.InputHTMLAttributes<HTMLInputElement>, "type">;

export function PasswordInput(props: Props) {
  const [visible, setVisible] = useState(false);
  return <span className="password-field"><input autoCapitalize="none" autoCorrect="off" spellCheck={false} {...props} type={visible ? "text" : "password"}/><button type="button" className="password-field__toggle" aria-label={visible ? "Parolayı gizle" : "Parolayı göster"} aria-pressed={visible} onClick={() => setVisible(value => !value)}>{visible ? <EyeOff size={16} aria-hidden="true"/> : <Eye size={16} aria-hidden="true"/>}</button></span>;
}
