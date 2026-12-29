<template>
  <!-- 1:1 定稿插画符号库（文件夹、CAD 图纸、发票），来自《页面对照册.html》 -->
  <svg xmlns="http://www.w3.org/2000/svg" width="0" height="0" style="position:absolute" aria-hidden="true">
    <defs>
      <linearGradient id="si-back" x1="0" y1="0" x2=".95" y2="1">
        <stop stop-color="#009b87" />
        <stop offset="1" stop-color="#006c67" />
      </linearGradient>
      <linearGradient id="si-face" x1="0" y1="0" x2=".8" y2="1">
        <stop stop-color="#8af0d6" />
        <stop offset=".52" stop-color="#40cdb1" />
        <stop offset="1" stop-color="#0aa38e" />
      </linearGradient>
      <linearGradient id="si-folio" x1="0" y1="0" x2=".4" y2="1">
        <stop stop-color="#ffffff" />
        <stop offset="1" stop-color="#d0e9f0" />
      </linearGradient>
      <linearGradient id="si-print" x1=".3" y1="0" x2=".7" y2="1">
        <stop stop-color="#fffdfa" />
        <stop offset="1" stop-color="#ffdbc7" />
      </linearGradient>
      <linearGradient id="si-drawing" x1="0" y1="0" x2=".8" y2="1">
        <stop stop-color="#6cbef6" />
        <stop offset="1" stop-color="#2778c4" />
      </linearGradient>
      <pattern id="si-net" width="13" height="13" patternUnits="userSpaceOnUse">
        <path d="M0 13V0H13" stroke="#fff" stroke-width=".8" fill="none" opacity=".49" />
      </pattern>
      <symbol id="si-folder" viewBox="0 0 225 180">
        <ellipse cx="116" cy="151" rx="74" ry="12" fill="#038272" opacity=".12" />
        <g transform="rotate(-7 114 98)">
          <path d="M32 69Q30 57 42 57H84Q89 57 96 69H171Q179 69 179 79L180 143Q180 151 171 151H54Q46 151 44 142Z" fill="url(#si-back)" />
          <g transform="translate(40 38) rotate(-11 34 45)">
            <rect width="67" height="89" rx="5" fill="url(#si-folio)" stroke="#acd5d8" />
            <path d="M11 44H56M11 54H56M11 64H41" stroke="#acd5d8" stroke-width="3" />
            <rect x="-6" y="11" width="32" height="24" rx="4" fill="#2e7bda" />
            <text x="10" y="28" fill="white" font-size="16" text-anchor="middle" font-weight="700">W</text>
          </g>
          <g transform="translate(124 43) rotate(16 28 47)">
            <rect width="62" height="90" rx="5" fill="url(#si-folio)" stroke="#acd5d8" />
            <path d="M10 43H52M10 52H52M10 61H52M29 43V61" stroke="#76c3b9" stroke-width="2" />
            <rect x="34" y="9" width="32" height="26" rx="4" fill="#059d6c" />
            <text x="50" y="27" fill="white" font-size="16" text-anchor="middle" font-weight="700">X</text>
          </g>
          <g transform="translate(82 21) rotate(7 34 56)">
            <path d="M0 6Q0 0 6 0H52L72 20V106H0Z" fill="url(#si-folio)" stroke="#adcfd3" />
            <path d="M52 0V15Q52 20 57 20H72Z" fill="#bedae5" />
            <path d="M12 52H57M12 62H51M12 72H38" stroke="#b9cfda" stroke-width="3" stroke-linecap="round" />
            <rect x="-5" y="17" width="44" height="25" rx="4" fill="#f05b53" />
            <text x="17" y="34" text-anchor="middle" font-size="14" font-weight="700" fill="white">PDF</text>
          </g>
          <path d="M43 145L52 96Q53 87 63 87H109L120 80H192Q202 80 198 91L183 143Q181 152 172 152H50Q43 152 43 145Z" fill="url(#si-face)" stroke="#13b29e" />
          <path d="M54 97Q55 89 64 89H109L120 82H190Q200 82 196 91" fill="none" stroke="#affbea" stroke-width="2" />
          <path d="M121 130L125 104M113 114L125 104L134 114" stroke="white" fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="5" />
        </g>
      </symbol>
      <symbol id="si-plan" viewBox="0 0 155 110">
        <g transform="translate(33 11) rotate(13 60 50)">
          <rect width="132" height="105" rx="6" fill="#a8d6f5" />
          <rect x="5" y="4" width="129" height="98" rx="5" fill="#f5fafc" />
          <rect x="4" y="9" width="136" height="106" rx="3" fill="url(#si-drawing)" />
          <rect x="4" y="9" width="136" height="106" rx="3" fill="url(#si-net)" />
          <g stroke="white" fill="none">
            <path d="M18 77V39L48 24L76 39L113 39V77Z M18 39H76V77 M48 24V39M32 77V50H62V77M84 48H105V61H84ZM99 48V61M91 48V61M32 59H62M32 67H62" stroke-width="1.6" />
            <path d="M14 87H116M18 82V92M113 82V92M68 20V88" stroke-dasharray="3 2" />
          </g>
        </g>
        <path fill="#b7dcfa" stroke="#3c90d0" stroke-width="1.4" fill-rule="evenodd" d="M12 111L35 51L96 111ZM33 98L40 78L61 98Z" />
        <path stroke="#327db0" d="M34 61L39 64M31 68L34 70M29 75L32 77M26 82L31 85M23 89L26 91M20 96L23 98" />
      </symbol>
      <symbol id="si-inv" viewBox="0 0 155 110">
        <g transform="translate(24 33) rotate(-10 65 35)">
          <rect x="10" y="10" width="126" height="80" rx="5" fill="#efaf88" />
          <rect x="5" y="5" width="126" height="80" rx="5" fill="#fffaf4" stroke="#e9a885" />
          <rect width="126" height="80" rx="5" fill="url(#si-print)" stroke="#de9670" />
          <g fill="none" stroke="#d27e55">
            <path d="M8 33H118V62H8ZM8 42H118M8 53H118M65 33V62M90 33V62M9 68H48M73 68H105" />
            <path d="M42 14H84M11 26H36M79 26H115" stroke-width="3" />
          </g>
          <path d="M8 7H13V12H8ZM16 7H21V12H16ZM8 15H13V20H8ZM16 15H18V17H16ZM19 18H21V20H19Z" fill="#bc7456" />
          <ellipse cx="85" cy="44" rx="17" ry="13" stroke="#e76e52" stroke-width="2" fill="none" transform="rotate(-14 85 44)" />
          <text x="84" y="49" text-anchor="middle" font-weight="700" fill="#e76e52" font-size="15">¥</text>
        </g>
      </symbol>
    </defs>
  </svg>
</template>
