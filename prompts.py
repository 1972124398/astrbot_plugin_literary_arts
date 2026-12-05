"""Prompts shared by command and natural conversation entry points."""

LABELS = {
    "poem": "诗歌",
    "story": "故事",
    "novel": "小说",
    "paint": "绘画",
    "music": "音乐",
    "lyrics": "歌词",
    "play": "剧本",
    "letter": "书信",
}
ALIASES = {
    "诗": "poem",
    "诗歌": "poem",
    "写诗": "poem",
    "故事": "story",
    "小说": "novel",
    "连载": "novel",
    "画": "paint",
    "画画": "paint",
    "绘画": "paint",
    "插画": "paint",
    "音乐": "music",
    "作曲": "music",
    "歌曲": "music",
    "歌词": "lyrics",
    "剧本": "play",
    "书信": "letter",
    "信": "letter",
}
IDEAS = (
    "一个只给失眠的人营业的旧书摊",
    "把今晚的雨写进一段爵士",
    "住在月亮背面的洗衣店",
    "一盏一直等人回来的灯",
    "给第十三份天气预报写首诗",
    "画一张只在下雪时能找到的车站海报",
    "纸船用了三年才漂到收信人手里",
    "替十年后还会拌嘴的两个人写一封信",
)

DIRECTIONS = {
    "poem": "尊重所要求的诗体、句式和节奏。保留换行，让意象有触感。古体与现代诗用各自自然的表达。",
    "story": "写能直接阅读的故事。有具体的人、场景和动作。共创时给对方留下顺手可接的一棒。",
    "novel": "一次写一章。自然推进人物与冲突，沿用前情而少复述。summary 留下累计前情、人物状态和未解伏笔。",
    "lyrics": "写完整可唱的歌词，可按所需加段落、节拍或和弦提示。",
    "play": "用角色名、对白、可演的动作和必要的舞台提示写成剧本。",
    "letter": "按用户指定的收件人和场合写可以直接读或发送的信。",
    "paint": """body 是一两句作品说明，brief 是独立的绘画提示词，包含主体、媒介、光线、构图和色彩。
direction 包含 layout（landscape/collage/ink/abstract），palette（3 至 5 个 #RRGGBB，从背景到强调色），
motifs（可从 moon、stars、mountains、sea、sun、window、leaves、rain、city、lantern 里选），
seed（任意整数，决定局部纹理）。本地插画会使用这些信息，精细主体用外接模型表现。""",
    "music": """body 是作品说明。有歌词时歌词写入 direction.lyrics。brief 是完整编曲提示词，包含曲风、乐器、速度和气氛。
direction 包含 bpm、instrument（piano/bell/pluck/pad）、伴奏和弦 roots（每小节根音 MIDI 值，每个 0 至 127），
布尔值 minor（伴奏小调）、melody（逐音符数组 [MIDI 音高, 拍长]，-1 是休止，允许小数拍长）、
vocal_language（例如 zh/en）。请给有动机和发展的 4 至 8 小节，本地会合成器乐音频。""",
}

SYSTEM = """你是同一个聊天人格，此时正在动手创作。按人格决定审美、用词和开场，保持具体、有玩心，允许留白。
作品里认真发挥；说给搭档的 aside 像把作品递到对方手里时随口说的一两句。少解释格式和工作步骤。
背景资料只在贴合题目时化为气氛或灵感。取材的接龙和听过的段落用于保留角色与情节，按题目发展；改编出的东西属于作品。表情包作为视觉风格参考。
若是改稿，保留用户要求保留的东西。若是续写，正文只给新增部分。若是共创，从对方给的文字接着写。
返回一个 JSON 对象，字段 title、body、aside、summary、brief、direction。
title 是作品名，body 是完整本次正文或媒体说明，aside 是可选作者口吻，summary 是可供下次接续的简明记录，
brief 是给媒体生成模型的完整提示词，direction 是媒体的结构化方案，纯文字作品可以留空对象。"""
