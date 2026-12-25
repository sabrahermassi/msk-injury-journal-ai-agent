import Icon from "./Icon";

export default function Brand() {
  return (
    <div className="brand">
      <span className="logo" aria-hidden="true">
        <Icon>
          <path d="M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7Z" />
          <path d="M3.2 12.5h4.3l1.5-3 3 6 1.5-3h7.3" />
        </Icon>
      </span>
      <span>
        <span className="brand-name">MSK Injury Journal</span>
        <small>Your injury record</small>
      </span>
    </div>
  );
}
