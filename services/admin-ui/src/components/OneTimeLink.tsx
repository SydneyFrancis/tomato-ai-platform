interface Props {
  email: string;
  url: string;
  onClose: () => void;
}

export default function OneTimeLink({ email, url, onClose }: Props) {
  return (
    <div className="bg-green-50 border border-green-200 rounded-lg p-3 mb-4 text-sm">
      <div className="flex justify-between gap-3">
        <p className="font-medium text-green-800">Send this link to {email}. It is shown once, works once and expires in 72 hours.</p>
        <button onClick={onClose} className="text-green-800 hover:underline">Close</button>
      </div>
      <code className="block mt-1 bg-white p-2 rounded border text-xs break-all">{url}</code>
    </div>
  );
}
