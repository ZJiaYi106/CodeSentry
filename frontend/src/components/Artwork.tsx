import { CodeXml, GitBranch, Terminal, Layers3, ShieldCheck } from "lucide-react";

const wires = [
  "M-5 164 108 220 167 190 314 264",
  "M-5 218 139 290 208 255 336 319",
  "M-5 376 104 322 161 350 244 309",
  "M27 520 128 469V415L270 344",
  "M155 625 251 577V479L351 429",
  "M804 224 725 264 644 224 541 275",
  "M812 344 701 289 629 325 546 283",
  "M810 490 618 394 568 419 464 367",
  "M709 618V511L551 432",
  "M455 612V516L408 493",
];

function Plate({ y, top = false }: { y: number; top?: boolean }) {
  return <g transform={"translate(400 " + y + ")"}>
    <path d="M-191 -5 V11 Q-191 21 -177 28 L-24 105 Q0 117 24 105 L177 28 Q191 21 191 11 V-5"
      fill="url(#edge)" stroke="#918dff" strokeWidth="1.2"/>
    <path d="M-188 16Q-186 20 -176 25L-24 101 Q0 113 24 101L176 25Q186 20 188 16" fill="none" stroke="#e4eaff" opacity=".65"/>
    <path id={top ? "cover" : undefined} d="M-177 -23 -24 -100 Q0 -112 24 -100 L177 -23 Q206 -8 177 7 L24 84 Q0 96 -24 84 L-177 7 Q-206 -8 -177 -23Z"
      fill={top ? "url(#crystal)" : "url(#sheet)"} stroke="url(#rim)" strokeWidth="2"/>
    <path d="M-167 -18 -20 -92 Q0 -102 20 -92 L167 -18 Q187 -8 167 2 L20 76 Q0 86 -20 76 L-167 2 Q-187 -8 -167 -18Z"
      fill="none" stroke="#ccdfff" opacity=".52" strokeWidth="1"/>
    {!top && <>
      <path d="M-130 -8 0 57 130 -8 0 -73Z" stroke="#edeaff" fill="#776fff" fillOpacity=".55"/>
      <ellipse cy="-6" rx="110" ry="47" fill="#796aff" filter="url(#light)"/>
    </>}
    <g transform="translate(-153 28) skewY(26.56)">
      {[0, 9, 18].map(i => <rect key={i} x={i} y="0" width="5" height="5" rx="2" fill="#eefcff" />)}
    </g>
    <path d="M82 68 151 33" stroke="#d9edff" strokeWidth="3" strokeLinecap="round"/>
    <path d="M82 68 151 33" stroke="white" strokeWidth="5" filter="url(#soft)"/>
  </g>;
}

export default function Artwork({ slide }: { slide: number }) {
  const Mark = [CodeXml, Layers3, ShieldCheck][slide];
  return <svg aria-hidden="true" className="artwork" viewBox="0 0 800 640" fill="none">
    <defs>
      <linearGradient id="sheet" x1="0" y1="0" x2=".8" y2="1">
        <stop stopColor="#322784" /><stop offset=".6" stopColor="#5346c7" /><stop offset="1" stopColor="#362e9b" />
      </linearGradient>
      <linearGradient id="edge">
        <stop stopColor="#b9c8ff"/><stop offset=".04" stopColor="#5451bd"/><stop offset=".46" stopColor="#4540b0"/>
        <stop offset=".5" stopColor="#a89aff"/><stop offset=".54" stopColor="#6551ee"/><stop offset=".95" stopColor="#5044c5"/><stop offset="1" stopColor="#bbceff"/>
      </linearGradient>
      <linearGradient id="rim" x2=".8" y2=".8">
        <stop stopColor="white"/><stop offset=".35" stopColor="#9abbff"/><stop offset=".62" stopColor="#fff"/><stop offset="1" stopColor="#d7e6ff"/>
      </linearGradient>
      <linearGradient id="crystal" x2="1" y2="1">
        <stop stopColor="#bdbbff"/><stop offset=".26" stopColor="#8681ff"/><stop offset=".6" stopColor="#5e53f3"/><stop offset=".84" stopColor="#8a82fc"/><stop offset="1" stopColor="#bfbaff"/>
      </linearGradient>
      <radialGradient id="ambient">
        <stop stopColor="#6955ff" stopOpacity=".97"/><stop offset="1" stopColor="#4430ee" stopOpacity="0"/>
      </radialGradient>
      <filter id="light" x="-100%" y="-180%" width="300%" height="460%"><feGaussianBlur stdDeviation="21"/></filter>
      <filter id="soft" x="-70%" y="-100%" width="240%" height="300%"><feGaussianBlur stdDeviation="4"/></filter>
      <pattern id="lattice" patternUnits="userSpaceOnUse" width="116" height="58">
        <path d="M0 0 116 58 M0 58 116 0" stroke="#969aff" strokeOpacity=".17" strokeWidth=".9"/>
        <circle r="1.3" cx="58" cy="29" fill="#b4ccff" opacity=".42"/>
      </pattern>
    </defs>
    <ellipse cx="400" cy="340" rx="339" ry="244" fill="url(#ambient)" opacity=".72"/>
    <g transform="translate(0 21)"><rect width="800" y="100" height="545" fill="url(#lattice)" /></g>
    {wires.map((d,i) => <g key={d}>
      <path d={d} stroke="#8886ff" strokeWidth="1.4" strokeLinejoin="round" opacity=".55" />
      <path className="signal" style={{animationDelay: -i * .59 + "s"}} d={d} stroke="#d4eaff" strokeWidth="1.8" strokeDasharray="26 385" />
    </g>)}
    {[ [108,220], [104,322], [251,479], [128,415], [644,224], [701,289], [618,394], [709,511], [455,516] ].map(([x,y]) =>
      <g key={x} transform={"translate("+x+" "+y+")"}>
        <circle r="8" fill="#9182ff" filter="url(#soft)" /><circle r="3" fill="#eeeaff"/>
      </g>)}
    <g opacity=".58" stroke="#a6aaff" strokeDasharray="3 5">
      <path d="M209 83V417 M591 74V422 M400 18V140 M400 370V524"/>
      <path d="m173 204 227-114 227 114-227 114Z"/>
    </g>
    <ellipse cx="400" cy="432" rx="180" ry="53" fill="#191457" opacity=".8" filter="url(#light)" />
    <Plate y={386}/><Plate y={310}/>
    <g className="levitate">
      <Plate y={228} top />
      <g transform="matrix(1 .49 -1 .49 400 220)" stroke="white">
        <Mark x="-69" y="-69" width="138" height="138" strokeWidth={2.1} color="white" />
      </g>
    </g>
    {[[177,314],[613,166]].map(([x,y],i)=>{
      const Icon = i ? GitBranch : Terminal;
      return <g key={x} transform={"translate("+x+" "+y+")"}>
        <path d="M0 39 V90" stroke="#afbcff" opacity=".6" strokeDasharray="3 4"/>
        <rect x="-33" y="-33" width="66" height="66" rx="18" fill="#2e286e" fillOpacity=".92" stroke="#8685e9" strokeWidth="1.5"/>
        <Icon x="-16" y="-16" color="#dfdcff" width="32" height="32" strokeWidth="1.8" />
      </g>;
    })}
  </svg>;
}
