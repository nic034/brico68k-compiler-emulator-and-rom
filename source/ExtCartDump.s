	include "inc/define.inc"

	global EXT_CART_DUMP
	global EXT_CART_BANK

	section text

; P1: even CPU address in the fixed P or banked P window.
; P2: 1..500 words. P3: 0 (read current mapping), or 1..8 for standard
; P2 bank 0..7. The standard latch is returned to bank 0 before EOT.
; CD1 <address> <selector> <word count> <big-endian hex> <CRC-16/CCITT-FALSE>
; 28 framing characters + 4 per word fit in the 2047-word BricoNeo ring.
EXT_CART_DUMP:
	moveq #0,d7
	bra.s CART_PARAMS
EXT_CART_BANK:
	moveq #1,d7
CART_PARAMS:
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
	tst.l d7
	bne.s .checkCustom

	cmpi.l #$100000,d1
	bhs.s .checkP2
	tst.l d6
	bne .invalid
	cmpi.l #$100000,d0
	bhi .invalid
	bra .header
.checkP2:
	cmpi.l #$200000,d1
	blo .invalid
	cmpi.l #$300000,d1
	bhs .invalid
	cmpi.l #$300000,d0
	bhi .invalid
	cmpi.l #8,d6
	bhi .invalid
	bra .header

; CartBank P3 = $PPBB for SMA (profile 1..6, LUT index), or $8000..$800F
; for PVC (logical 1 MiB bank in bits 1..3, bit 0 selects its last 8 KiB).
; P1/P2 still identify an even CPU address and a count of 1..500 words.
.checkCustom:
	cmpi.l #$200000,d1
	blo .invalid
	cmpi.l #$300000,d1
	bhs .invalid
	cmpi.l #$300000,d0
	bhi .invalid
	cmpi.l #$8000,d6
	bhs.s .checkPVC
	move.l d6,d2
	lsr.l #8,d2
	subq.l #1,d2
	cmpi.l #5,d2
	bhi .invalid
	mulu #20,d2
	lea .smaProfiles(pc),a1
	adda.l d2,a1
	movea.l (a1)+,a3			; word write register
	moveq #0,d4
	move.b d6,d4			; logical SMA index
	cmp.b 8(a1),d4
	bhs .invalid
	move.l #$2FE446,d2		; ID register is not P ROM
	moveq #2,d7
.checkSMAHole:
	cmp.l d2,d1
	bhi.s .nextSMAHole
	cmp.l d2,d0
	bhi .invalid
.nextSMAHole:
	move.l (a1)+,d2			; PRNG addresses for this revision
	dbra d7,.checkSMAHole
	subq.l #4,a1			; back to index count byte
	addq.l #1,a1
	cmpi.w #$9A37,($2FE446).l
	bne .noSMA
	moveq #0,d2
	moveq #0,d5
	moveq #5,d7
.smaBit:
	move.b (a1)+,d2			; logical bit 0..5 -> selector bit position
	lsr.b #1,d4
	bcc.s .nextSMABit
	bset d2,d5
.nextSMABit:
	dbra d7,.smaBit
	movea.l d5,a4
	bra.s .header

.checkPVC:
	cmpi.l #$800F,d6
	bhi .invalid
	moveq #14,d2
	and.w d6,d2
	lsl.w #8,d2
	lsl.w #3,d2			; $2FFFF2 = ROM offset >> 8
	btst #0,d6
	bne.s .pvcTail
	cmpi.l #$2FE000,d0		; end before PVC RAM/register overlay
	bhi .invalid
	bra.s .pvcReady
.pvcTail:
	cmpi.l #$202000,d0
	bhi .invalid
	addi.w #$0FE0,d2		; map the hidden last 8 KiB to $200000
.pvcReady:
	movea.l d2,a4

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
	cmpi.w #$8000,d6
	bhs.s .writePVC
	cmpi.w #8,d6
	bls.s .writeStandard
	move.w a4,(a3)
	bra.s .read
.writePVC:
	move.w #0,($2FFFF0).l
	move.w a4,($2FFFF2).l
	bra.s .read
.writeStandard:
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
	cmpi.w #$8000,d6
	bhs.s .resetPVC
	cmpi.w #8,d6
	bls.s .resetStandard
	move.w d0,(a3)
	bra.s .checksum
.resetPVC:
	move.w d0,($2FFFF0).l
	move.w d0,($2FFFF2).l
	bra.s .checksum
.resetStandard:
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
.noSMA:
	Print "ERROR: SMA signature $9A37 missing"
	jmp EOT_AND_WAIT

; Register, two read overlays (even addresses), index count, bit positions LSB first.
; Sources: NeoGeoDev NEO-SMA and MAME neogeo.cpp / prot_sma.cpp. Conservatively
; skip the two overlay words documented for Metal Slug 3 on both revisions.
.smaProfiles:
	dc.l $2FFFF0,$2FFFF8,$2FFFFA	; 1 KOF '99
	dc.b 33,14,6,8,10,12,5,0
	dc.l $2FFFC0,$2FFFCC,$2FFFF0	; 2 Garou
	dc.b 53,5,9,7,6,14,12,0
	dc.l $2FFFC0,$2FFFCC,$2FFFF0	; 3 Garou AES (garouh)
	dc.b 55,4,8,14,2,11,13,0
	dc.l $2FFFE4,$2FFFF8,$2FFFFA	; 4 Metal Slug 3
	dc.b 49,14,12,15,6,3,9,0
	dc.l $2FFFE4,$2FFFF8,$2FFFFA	; 5 Metal Slug 3 earlier (mslug3a)
	dc.b 49,15,3,1,6,12,11,0
	dc.l $2FFFEC,$2FFFD8,$2FFFDA	; 6 KOF 2000
	dc.b 36,15,14,7,3,10,5,0
