	include "inc/define.inc"

	global EXT_CART_DUMP

	section text

; P1: even CPU address in the fixed P or banked P window.
; P2: 1..500 words. P3: 0 (read current mapping), or 1..8 for standard
; P2 bank 0..7. The standard latch is returned to bank 0 before EOT.
; CD1 <address> <selector> <word count> <big-endian hex> <CRC-16/CCITT-FALSE>
; 28 framing characters + 4 per word fit in the 2047-word BricoNeo ring.
EXT_CART_DUMP:
	move.l (BRICO_COMMAND_PARAM_1).l,d1
	move.l (BRICO_COMMAND_PARAM_2).l,d3
	move.l (BRICO_COMMAND_PARAM_3).l,d6
	btst #0,d1
	bne .invalid
	tst.l d3
	beq .invalid
	cmpi.l #500,d3
	bhi .invalid
	move.l d3,d0
	add.l d0,d0
	add.l d1,d0			; exclusive end address

	cmpi.l #$100000,d1
	bhs.s .checkP2
	tst.l d6
	bne .invalid
	cmpi.l #$100000,d0
	bhi .invalid
	bra.s .header
.checkP2:
	cmpi.l #$200000,d1
	blo .invalid
	cmpi.l #$300000,d1
	bhs .invalid
	cmpi.l #$300000,d0
	bhi .invalid
	cmpi.l #8,d6
	bhi .invalid

.header:
	movea.l d1,a2
	Print "CD1 "
	move.l a2,d0
	JsrA6 printLong
	moveq #' ',d0
	PortWriteD0
	move.l d6,d0
	JsrA6 printWord
	moveq #' ',d0
	PortWriteD0
	move.l d3,d0
	JsrA6 printWord
	moveq #' ',d0
	PortWriteD0

	cmpa.l #$80,a2
	bhs.s .bank
	move.b d0,(REG_SWPROM).l
.bank:
	tst.l d6
	beq.s .read
	move.l d6,d0
	subq.l #1,d0
	move.b d0,($2FFFF1).l		; standard low-byte port write
.read:
	move.w #$FFFF,d5
	subq.w #1,d3
.word:
	WatchDog
	move.w (a2)+,d1
	cmpa.l #$80,a2
	bne.s .crcStart
	move.b d0,(REG_SWPBIOS).l	; only the first 128 bytes use the vector latch
.crcStart:
	eor.w d1,d5
	moveq #15,d7
.crcBit:
	add.w d5,d5
	bcc.s .crcNext
	eori.w #$1021,d5
.crcNext:
	dbra d7,.crcBit
	move.w d1,d0
	JsrA6 printWord
	dbra d3,.word

	cmpa.l #$80,a2
	bhs.s .bankReset
	move.b d0,(REG_SWPBIOS).l	; restore even if the request ended below $80
.bankReset:
	tst.l d6
	beq.s .checksum
	moveq #0,d0
	move.b d0,($2FFFF1).l
.checksum:
	moveq #' ',d0
	PortWriteD0
	move.w d5,d0
	JsrA6 printWord
	jmp EOT_AND_WAIT

.invalid:
	Print "ERROR: CartDump address, count or bank out of range"
	jmp EOT_AND_WAIT
